"""Progress from fast backfills and from a provider that stops returning data."""
import io
import sys
import unittest
from contextlib import redirect_stderr, redirect_stdout
from datetime import date
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event, current_thread
from unittest.mock import patch

import etf_vix30
import ho_vix30
import update_vix30 as updater
from vix30.progress import Progress, summary
from vix30.sources.sse import SnapshotPlan, fetch_snapshots


class ProgressTests(unittest.TestCase):
    def backfill(self, *options):
        output = io.StringIO()
        with TemporaryDirectory() as tmp:
            argv = ['update_vix30.py', '--start', '2023-01-01', '--end', '2024-03-05', '--ho-cache', tmp, *options]
            rates = {date(2024, 3, 4): 2, date(2024, 3, 5): 2}
            with (patch.object(sys, 'argv', argv), patch.object(updater, 'ROOT', Path(tmp)),
                  patch.object(updater, 'SOURCES', ()), redirect_stdout(output),
                  patch.object(ho_vix30, 'rates_by_day', return_value=rates),
                  patch.object(ho_vix30, 'monthly_zip', return_value=None),
                  patch.object(ho_vix30, '_day_chains', side_effect=[{}, OSError('missing settlement')]),
                  patch.object(etf_vix30, 'fetch_days', return_value=[]),
                  self.assertLogs(ho_vix30.LOG, 'WARNING') as warnings):
                self.assertEqual(updater.main(), 0)
        self.assertIn('missing settlement', warnings.output[0])
        return output.getvalue()

    def test_fast_backfill_has_one_ho_start_and_result_but_no_monthly_burst(self):
        output = self.backfill()
        self.assertIn('1M Shibor', output)
        self.assertEqual(output.count('] HO '), 2)
        self.assertNotIn('交易所结算', output)
        self.assertNotIn('no_ho=', output)
        self.assertIn('HO 已暂存 1 个交易日，保留原值 0 日（耗时', output)
        self.assertIn('发布 生成报表和下载包', output)

    def test_verbose_preserves_months_and_counts_even_without_heartbeat(self):
        with patch('vix30.progress.Thread') as thread:
            output = self.backfill('--verbose', '--progress-interval', '0')
        thread.assert_not_called()
        self.assertEqual(output.count('读取交易所结算及到期参数'), 15)
        self.assertIn('HO 202301', output)
        self.assertIn('HO 202403', output)
        self.assertIn('no_ho=1', output)
        self.assertIn('构建离线下载包', output)

    def test_blocked_stage_flushes_latest_detail_and_stops_before_propagating_failure(self):
        flushed, workers = Event(), []
        first, last = date(2024, 3, 4), date(2024, 3, 5)
        plan = SnapshotPlan([first, last], [], [], {})

        def risk(etf, day):
            if day == last:
                self.assertTrue(flushed.wait(3), 'no progress while the provider blocked')
            return {etf: day}

        class Output(io.StringIO):
            def flush(self):
                if '510050 读取上交所风险快照 2/2（2024-03-05）' in self.getvalue():
                    workers.append(current_thread())
                    flushed.set()

        output = Output()
        with redirect_stdout(output), self.assertRaisesRegex(OSError, 'offline'):
            with Progress(interval=0.01).stage('510050', '读取行情'):
                metadata, _ = fetch_snapshots('510050', plan, risk=risk, listings=self.fail)
                self.assertEqual(list(metadata), [first, last])
                summary('应丢弃的结果')
                raise OSError('offline')
        self.assertFalse(workers[-1].is_alive())
        self.assertNotIn('应丢弃的结果', output.getvalue())

    def test_invalid_interval_is_a_cli_error(self):
        with (patch.object(sys, 'argv', ['update_vix30.py', '--progress-interval', '-1']),
              redirect_stderr(io.StringIO()) as errors, self.assertRaises(SystemExit) as exit):
            updater.main()
        self.assertEqual(exit.exception.code, 2)
        self.assertIn('--progress-interval', errors.getvalue())
