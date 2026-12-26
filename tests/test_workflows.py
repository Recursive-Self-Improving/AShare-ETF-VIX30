"""Public entry points and publication boundaries. No network or in-place rebuilds."""
import csv
import gzip
import io
import json
import lzma
import subprocess
import sys
import unittest
from contextlib import ExitStack, redirect_stderr, redirect_stdout
from datetime import date
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
from zipfile import ZipFile

import etf_vix30
import fetch_chinext
import fetch_sse_etf
import ho_vix30
import update_vix30 as updater
from vix30 import history, publication

DAY = date(2024, 3, 4)
HEADER = 'trade_date,expiry,strike,cp,settle,contract_code,close\n'


class PublicationTests(unittest.TestCase):
    def setUp(self):
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.stage = self.root / 'staging'
        self.stage.mkdir()
        self.output = io.StringIO()
        self.errors = io.StringIO()
        contexts = ExitStack()
        self.addCleanup(contexts.close)
        contexts.enter_context(patch.object(updater, 'ROOT', self.root))
        # Exercise the real bundle and installation steps without copying runtime sources.
        contexts.enter_context(patch.object(updater, 'SOURCES', ()))
        contexts.enter_context(redirect_stdout(self.output))
        contexts.enter_context(redirect_stderr(self.errors))

    def update(self, rates, etfs, ho=()):
        with (patch.object(ho_vix30, 'rates_by_day', side_effect=rates),
              patch.object(ho_vix30, 'fetch_days', return_value=ho),
              patch.object(etf_vix30, 'fetch_days', side_effect=etfs)):
            return updater.update(DAY, DAY, self.root, self.stage)

    def test_bad_chain_count_does_not_publish_any_part_of_that_market(self):
        def fetch(market, first, end, rates, path):
            if market == '159915':
                return []
            with gzip.open(path, 'wt') as f:
                f.write(HEADER + f'{DAY},2024-04-24,2.1,P,0.12,1,0.1\n')
            return [dict(trade_date=DAY, etf=market, status='front_gt_30d', qvix_estimate_pct=22,
                         shibor_1m_pct=rates[DAY], standard_contracts=2 if market == '588000' else 1)]

        ledger = self.root / updater.ledger_name('588000')
        old = 'trade_date,shibor_1m_pct,qvix_estimate_pct\n2024-03-04,1.8,20\n'
        ledger.write_text(old)
        self.assertEqual(self.update(lambda *_: {DAY: 2}, fetch), 1)
        self.assertIn('588000 未发布', self.errors.getvalue())
        self.assertIn('更新未全部成功（588000）', self.errors.getvalue())
        self.assertNotIn('588000 已暂存', self.output.getvalue())
        self.assertIn('510050 已暂存 1 个交易日', self.output.getvalue())
        self.assertEqual(ledger.read_text(), old)
        self.assertFalse((self.root / '588000_chain.csv.gz').exists())
        self.assertTrue((self.root / '510050_chain.csv.gz').is_file())
        with (self.root / 'three_markets_vix30.csv').open(encoding='utf-8-sig', newline='') as f:
            row, = csv.DictReader(f)
        self.assertEqual((row['510050_qvix_estimate_pct'], row['588000_qvix_estimate_pct']), ('22', '20'))

    def test_failed_rate_feed_uses_only_same_day_history_and_still_reports_failure(self):
        ledger = self.root / updater.ledger_name('ho')
        ledger.write_text('trade_date,shibor_1m_pct\n2024-03-01,3\n2024-03-04,1.75\n')
        calls = []

        def fetch(market, first, end, rates, path):
            calls.append((market, dict(rates)))
            return []

        self.assertEqual(self.update(OSError('offline'), fetch), 1)
        self.assertEqual(calls, [(m, {DAY: 1.75}) for m in etf_vix30.LISTING_DATES])
        self.assertEqual(list(self.root.glob('*.html')), [])

    def test_no_rate_observations_means_no_download_or_publication(self):
        self.assertEqual(self.update(lambda *_: {}, AssertionError('unexpected fetch')), 0)
        self.assertEqual(list(self.root.iterdir()), [self.stage])

    def test_failed_rate_feed_without_history_does_not_claim_an_empty_observation(self):
        self.assertEqual(self.update(OSError('offline'), AssertionError('unexpected fetch')), 1)
        self.assertIn('offline', self.errors.getvalue())
        self.assertIn('没有可用的同日历史利率', self.errors.getvalue())
        self.assertNotIn('区间内没有 1M Shibor 观测', self.output.getvalue())

    def test_invalid_fetch_does_not_leave_partial_ledger(self):
        temp = self.stage / 'market'
        temp.mkdir()
        rows = [dict(trade_date=DAY, status='exact_30d', vix30_pct=20)] * 2
        table = {}
        with patch.object(ho_vix30, 'fetch_days', return_value=rows), self.assertRaises(ValueError):
            updater.merge_market('ho', DAY, DAY, table, {}, self.root, self.stage, temp)
        self.assertEqual(table, {})
        self.assertFalse(list(temp.iterdir()))

    def test_duplicate_after_rejected_partial_record_still_fails(self):
        table = {str(DAY): {'vix30_pct': '20'}}
        rows = [dict(trade_date=DAY, status='no_bracket'),
                dict(trade_date=DAY, status='exact_30d', vix30_pct=21)]
        with patch.object(ho_vix30, 'fetch_days', return_value=rows), self.assertRaisesRegex(ValueError, '重复'):
            updater.merge_market('ho', DAY, DAY, table, {}, self.root, self.stage, self.stage)
        self.assertEqual(table[str(DAY)], {'vix30_pct': '20'})

    def test_failed_ledger_write_cannot_leak_new_reading_to_other_reports(self):
        table = {str(DAY): {'vix30_pct': '20'}}
        incoming = [dict(trade_date=DAY, status='exact_30d', vix30_pct=21)]
        with patch.object(history, 'write_ledger', side_effect=OSError('full')), self.assertRaises(OSError):
            history.stage_market(self.root, self.stage, 'ho', DAY, DAY, table, incoming, self.stage)
        self.assertEqual(table[str(DAY)], {'vix30_pct': '20'})

    def test_truncated_binary_feed_does_not_block_healthy_ho_market(self):
        archive = self.root / 'bars.zip'
        with ZipFile(archive, 'w') as f:
            f.writestr('9#1.day', b'broken')

        def fetch(market, first, end, rates, path):
            if market == '159915':
                fetch_chinext.archive_end(archive)
            return []

        rows = [dict(trade_date=DAY, status='exact_30d', vix30_pct=21)]
        self.assertEqual(self.update(lambda *_: {DAY: 2}, fetch, rows), 1)
        self.assertIn('159915 未发布', self.errors.getvalue())
        self.assertEqual(updater.load_ledger(self.root / updater.ledger_name('ho'))[str(DAY)]['vix30_pct'], '21')

    def test_bad_xz_keeps_previous_bundle_and_publishes_healthy_market(self):
        chain = self.root / '510050_chain.csv.xz'
        chain.write_bytes(b'bad xz')
        bundle = self.root / updater.BUNDLE
        bundle.write_bytes(b'previous')
        (self.stage / updater.BUNDLE).write_bytes(b'stale')

        def fetch(market, first, end, rates, path):
            if market != '510050':
                return []
            path.write_bytes(gzip.compress((HEADER + f'{DAY},2024-04-24,2.1,P,0.12,1,0.1\n').encode()))
            return [dict(etf=market, trade_date=DAY, standard_contracts=1, status='insufficient_chain')]

        ho = [dict(trade_date=DAY, status='exact_30d', vix30_pct=21)]
        self.assertEqual(self.update(lambda *_: {DAY: 2}, fetch, ho), 1)
        self.assertIn('510050 未发布', self.errors.getvalue())
        self.assertIn('下载包', self.errors.getvalue())
        self.assertEqual(chain.read_bytes(), b'bad xz')
        self.assertFalse((self.root / updater.ledger_name('510050')).exists())
        self.assertEqual(bundle.read_bytes(), b'previous')
        self.assertEqual(updater.load_ledger(self.root / updater.ledger_name('ho'))[str(DAY)]['vix30_pct'], '21')
        self.assertTrue(all((self.root / name).is_file() for name in updater.REPORTS))

    def test_truncated_xz_detected_only_during_bundling_still_fails_update(self):
        (self.root / '588000_chain.csv.xz').write_bytes(lzma.compress(HEADER.encode())[:-4])
        ho = [dict(trade_date=DAY, status='exact_30d', vix30_pct=21)]
        self.assertEqual(self.update(lambda *_: {DAY: 2}, lambda *_: [], ho), 1)
        self.assertIn('588000_chain.csv.xz', self.errors.getvalue())
        self.assertTrue((self.root / updater.ledger_name('ho')).is_file())
        self.assertFalse((self.root / updater.BUNDLE).exists())

    def test_null_sse_expiry_skips_the_maturity_and_publishes_healthy_ho(self):
        with ZipFile(self.root / 'shqqday.zip', 'w') as archive:
            archive.writestr('8#10000001.day', fetch_sse_etf.RECORD.pack(20240304, 0, 0, 0, .1, 0, 0, .2))
        rows = [dict(SECURITY_ID='10000001', CONTRACT_ID='588000C2403M02500', TRADE_DATE=str(DAY),
                     EXPIRE_DATE=None, CONTRACT_UNIT='10000', CHANGEFLAG='否')]
        response = json.dumps({'result': rows}).encode(), rows
        fetch_days = etf_vix30.fetch_days

        def fetch(market, *args):
            return fetch_days(market, *args) if market == '588000' else []

        ho = [dict(trade_date=DAY, status='exact_30d', vix30_pct=21)]
        with (patch.object(fetch_sse_etf, 'CACHE', self.root),
              patch.object(fetch_sse_etf, 'sse', return_value=response)):
            self.assertEqual(self.update(lambda *_: {DAY: 2}, fetch, ho), 0)
        self.assertIn('Skipping unavailable SSE maturities', self.errors.getvalue())
        self.assertFalse((self.root / 'preinfo.json').exists())
        self.assertFalse((self.root / updater.ledger_name('588000')).exists())
        self.assertEqual(updater.load_ledger(self.root / updater.ledger_name('ho'))[str(DAY)]['vix30_pct'], '21')

    def test_wrongly_ordered_or_incomplete_slice_keeps_output_unchanged(self):
        old, new, out = (self.root / name for name in ('old.csv', 'new.csv', 'out.csv'))
        out.write_text('previous')
        counts = {'2024-03-04': 1, '2024-03-05': 1}
        for days in (['2024-03-05', '2024-03-04'], ['2024-03-04']):
            new.write_text(HEADER + ''.join(f'{day},2024-04-24,2.1,P,0.12,1,0.1\n' for day in days))
            with self.subTest(days=days), self.assertRaises(ValueError):
                updater.merge_slice(old, new, out, counts, check_counts=True)
            self.assertEqual(out.read_text(), 'previous')

    def test_offline_rebuild_regroups_late_contracts_before_publishing(self):
        days = ('2024-03-04', '2024-03-05')
        rates = 'trade_date,shibor_1m_pct\n2024-03-04,1.5\n2024-03-05,1.6\n2024-03-06,1.7\n'
        for market in etf_vix30.LISTING_DATES:
            (self.root / updater.ledger_name(market)).write_text(rates)
            with gzip.open(self.root / f'{market}_chain.csv.gz', 'wt') as stream:
                stream.write(HEADER)
                for strike, cp, price in [(90, 'P', 1), (100, 'C', 4), (100, 'P', 3), (110, 'C', 1)]:
                    for day in days:
                        stream.write(f'{day},2024-04-03,{strike},{cp},{price + 1},{strike}{cp},{price}\n')

        updater.rebuild_from_chains(self.stage)
        ledger = updater.load_ledger(self.root / updater.ledger_name('159915'))
        self.assertEqual(list(ledger), [*days, '2024-03-06'])
        self.assertEqual([row['standard_contracts'] for row in ledger.values()], ['4', '4', '0'])
        self.assertEqual(ledger[days[0]]['status'], 'exact_30d')
        self.assertTrue(ledger[days[0]]['legacy_vix30_pct'])
        self.assertEqual(ledger['2024-03-06']['status'], 'missing_chain')

    def test_publication_only_installs_declared_products(self):
        private = self.stage / 'qvix_vs_optbbs.html'
        private.write_text('local only')
        updater.publish(self.stage, {m: {} for m in updater.LISTED})
        self.assertFalse((self.root / private.name).exists())
        self.assertTrue(all((self.root / name).is_file() for name in updater.REPORTS))

    def test_gzip_update_replaces_only_the_requested_day_in_xz(self):
        chain = self.root / '510050_chain.csv.xz'
        older = '2024-03-01,2024-04-24,2.1,P,0.12,1,0.1\n'
        original = f'{DAY},2024-04-24,2.1,P,0.12,1,0.1\n'
        corrected = f'{DAY},2024-04-24,2.3,C,0.12,2,\n'
        chain.write_bytes(lzma.compress((HEADER + older + original).encode()))

        def fetch(market, first, end, rates, path):
            if market != '510050':
                return []
            path.write_bytes(gzip.compress((HEADER + corrected).encode()))
            return [dict(trade_date=DAY, etf=market, status='insufficient_chain', standard_contracts=1)]

        self.assertEqual(self.update(lambda *_: {DAY: 2}, fetch), 0)
        self.assertEqual(lzma.decompress(chain.read_bytes()).decode(), HEADER + older + corrected)
        self.assertFalse(chain.with_suffix('.gz').exists())

    def test_bad_count_keeps_the_previous_xz_intact(self):
        chain = self.root / '588000_chain.csv.xz'
        original = lzma.compress((HEADER + f'{DAY},2024-04-24,2.1,P,0.12,1,0.1\n').encode())
        chain.write_bytes(original)
        incoming = self.root / 'incoming.csv.gz'
        incoming.write_bytes(gzip.compress(HEADER.encode()))
        with self.assertRaisesRegex(ValueError, '合约行数'):
            updater.merge_slice(chain, incoming, chain, {str(DAY): 1}, check_counts=True)
        self.assertEqual(chain.read_bytes(), original)

    def test_in_place_merge_through_old_gzip_name_survives_offline_rebuild(self):
        first = f'{DAY},2024-04-24,2.1,P,0.12,1,0.1\n'
        extra = f'{DAY},2024-04-24,2.3,C,0.14,2,0.11\n'
        for market in etf_vix30.LISTING_DATES:
            (self.root / updater.ledger_name(market)).write_text(f'trade_date,shibor_1m_pct\n{DAY},2\n')
            (self.root / f'{market}_chain.csv.xz').write_bytes(lzma.compress((HEADER + first).encode()))

        old = self.root / '510050_chain.csv.gz'
        incoming = self.root / 'incoming.csv.gz'
        incoming.write_bytes(gzip.compress((HEADER + first + extra).encode()))
        updater.merge_slice(old, incoming, old, {str(DAY): 2}, check_counts=True)
        with updater.open_slice(old) as stream:
            self.assertEqual(stream.read(), HEADER + first + extra)
        updater.rebuild_from_chains(self.stage)
        ledger = updater.load_ledger(self.root / updater.ledger_name('510050'))
        self.assertEqual(ledger[str(DAY)]['standard_contracts'], '2')
        self.assertFalse(old.exists())

    def test_merge_through_missing_xz_name_respects_a_separate_output(self):
        stored = self.root / '510050_chain.csv.gz'
        original = HEADER + '2024-03-01,2024-04-24,2.1,P,0.12,1,0.1\n'
        stored.write_bytes(gzip.compress(original.encode()))
        incoming = self.root / 'incoming.csv'
        added = f'{DAY},2024-04-24,2.3,C,0.14,2,0.11\n'
        incoming.write_text(HEADER + added)
        output = self.root / 'export.csv.xz'
        updater.merge_slice(stored.with_suffix('.xz'), incoming, output, {str(DAY): 1}, check_counts=True)
        self.assertEqual(lzma.decompress(output.read_bytes()).decode(), original + added)
        self.assertEqual(gzip.decompress(stored.read_bytes()).decode(), original)


class OfflineBundleTests(unittest.TestCase):
    def test_bundle_encodes_staged_xz_as_gzip_without_installing_a_second_copy(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            stage = root / 'stage'
            stage.mkdir()
            name = '159915_chain.csv.xz'
            gz = '159915_chain.csv.gz'
            data = (HEADER + f'{DAY},2024-04-24,2.1,P,0.12,1,\n').encode()
            (root / name).write_bytes(lzma.compress(b'old'))
            (stage / name).write_bytes(lzma.compress(data))
            publication.build_bundle(root, stage, ())
            with ZipFile(stage / updater.BUNDLE) as bundle:
                self.assertEqual(bundle.namelist(), [gz])
                self.assertEqual(gzip.decompress(bundle.read(gz)), data)
            publication.install(root, stage)
            self.assertEqual(lzma.decompress((root / name).read_bytes()), data)
            self.assertFalse((root / gz).exists())
            self.assertFalse((stage / gz).exists())

    def test_bundle_rejects_a_link_in_place_of_a_declared_source(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            private = root / 'private.txt'
            private.write_text('private')
            (root / 'vix30').mkdir()
            (root / 'vix30/chains.py').symlink_to(private)
            with self.assertRaisesRegex(ValueError, 'vix30/chains.py'):
                publication.build_bundle(root, root, ('vix30/chains.py',))

    def test_bundle_rejects_a_link_in_place_of_an_xz_chain(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            chain = root / '510050_chain.csv.xz'
            private = root / 'private.xz'
            private.write_bytes(lzma.compress(b'private'))
            chain.symlink_to(private)
            with self.assertRaisesRegex(ValueError, chain.name):
                publication.build_bundle(root, root, ())

    def test_bad_xz_preserves_the_previous_download_even_with_a_stale_gzip(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            bundle = root / updater.BUNDLE
            bundle.write_bytes(b'previous')
            (root / '510050_chain.csv.gz').write_bytes(gzip.compress(HEADER.encode()))
            (root / '510050_chain.csv.xz').write_bytes(b'bad xz')
            with self.assertRaises(lzma.LZMAError):
                publication.build_bundle(root, root, ())
            self.assertEqual(bundle.read_bytes(), b'previous')

    def test_extracted_download_rebuilds_every_published_file_and_itself(self):
        # The tracked outputs are the fixtures. Run from a different cwd, with no
        # PYTHONPATH/user packages to mask any source missing from the archive.
        with TemporaryDirectory() as tmp:
            stage = Path(tmp)
            extracted = stage / 'download'
            (stage / 'qvix.py').write_text('# unrelated staged file')
            updater.build_bundle(stage)
            with ZipFile(stage / updater.BUNDLE) as bundle:
                self.assertEqual(bundle.namelist(), list(publication.ENTRIES + publication.PRODUCTS))
                for market in etf_vix30.LISTING_DATES:
                    chain = updater.ROOT / f'{market}_chain.csv.xz'
                    data = gzip.decompress(bundle.read(f'{market}_chain.csv.gz'))
                    self.assertTrue(data == lzma.decompress(chain.read_bytes()), chain.name)
                self.assertEqual(bundle.read('qvix.py'), (updater.ROOT / 'qvix.py').read_bytes())
                self.assertIn('vix_chart.js', bundle.namelist())
                self.assertNotIn('qvix_vs_optbbs.html', bundle.namelist())
                self.assertFalse(any('__pycache__' in name for name in bundle.namelist()))
                bundle.extractall(extracted)
            # A local experiment and a link to a file outside the package must not enter the next ZIP.
            (extracted / 'vix30/local_notes.py').write_text('# private')
            private = stage / 'private.py'
            private.write_text('# outside the download')
            (extracted / 'vix30/sources/extra.py').symlink_to(private)
            for script in ('update_vix30', 'etf_vix30', 'ho_vix30', 'qvix_compare', 'qvix_snapshots',
                           'fetch_chinext', 'fetch_sse_etf'):
                with self.subTest(script=script):
                    help_text = subprocess.run([sys.executable, '-ES', str(extracted / f'{script}.py'), '--help'],
                                               cwd=stage, capture_output=True, text=True, check=False)
                    self.assertEqual(help_text.returncode, 0, help_text.stderr)
                    self.assertIn(f'{script}.py', help_text.stdout)
            run = subprocess.run([sys.executable, '-ES', str(extracted / 'update_vix30.py'), '--from-chains'],
                                 cwd=stage, capture_output=True, text=True, check=False)
            self.assertEqual(run.returncode, 0, run.stderr)
            for name in (*updater.REPORTS, *(updater.ledger_name(m) for m in updater.LISTED)):
                with self.subTest(name=name):
                    self.assertTrue((updater.ROOT / name).read_bytes() == (extracted / name).read_bytes(), name)
            with ZipFile(extracted / updater.BUNDLE) as rebuilt:
                self.assertNotIn('vix30/local_notes.py', rebuilt.namelist())
                self.assertNotIn('vix30/sources/extra.py', rebuilt.namelist())
            self.assertTrue((stage / updater.BUNDLE).read_bytes() == (extracted / updater.BUNDLE).read_bytes())
