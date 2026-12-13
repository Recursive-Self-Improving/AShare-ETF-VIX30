#!/usr/bin/env python3
"""Update yesterday (UTC), or backfill the inclusive --start/--end dates without dropping existing history."""
import argparse
import csv
import fcntl
import logging
import os
import sys
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
from zipfile import BadZipFile

import etf_vix30
import ho_vix30
from vix30 import history, publication
from vix30.files import load_ledger, merge_slice, open_slice, text_record, write_ledger
from vix30.markets import LISTED, REPORTS, chain_name, coverage_path, ledger_name
from vix30.publication import BUNDLE
from vix30.reports.ledgers import write_reports

ROOT = Path(__file__).resolve().parent
SOURCES = publication.source_files(ROOT)

__all__ = [
    'BUNDLE', 'LISTED', 'REPORTS', 'ROOT', 'SOURCES', 'build_bundle', 'coverage_path', 'ledger_name',
    'load_ledger', 'main', 'merge_market', 'merge_slice', 'open_slice', 'publish', 'rebuild_from_chains',
    'text_record', 'update', 'write_ledger', 'write_reports',
]


def merge_market(market, first, end, table, rates, cache, slices, stage):
    chain = slices / chain_name(market)
    if market == 'ho':
        incoming = ho_vix30.fetch_days(first, end, rates, cache)
    else:
        incoming = etf_vix30.fetch_days(market, first, end, rates, chain)
    return history.stage_market(ROOT, stage, market, first, end, table, incoming, chain)


def build_bundle(stage):
    publication.build_bundle(ROOT, stage, SOURCES)


def publish(stage, tables):
    write_reports(stage, tables)
    build_bundle(stage)
    publication.install(ROOT, stage)


def rebuild_from_chains(stage):
    tables = history.rebuild_ledgers(ROOT, stage)
    publish(stage, tables)
    print('已从本地期权链重算三只 ETF 的 QVIX 收盘估计、对照表、图表和下载包。')


def update(start, end, cache, stage):
    start = max(start, min(LISTED.values()))
    if start > end or (start.weekday() >= 5 and start + timedelta(days=7 - start.weekday()) > end):
        print('区间在上市前或只含周末；未改动文件。')
        return 0
    tables = {m: load_ledger(ROOT / ledger_name(m)) for m in LISTED}
    rates = history.historical_rates(tables, start, end)
    try:
        rates.update(ho_vix30.rates_by_day(start, end))
    except (OSError, ValueError, KeyError) as exc:
        # Rates may legitimately be missing, but a failed source is not a market holiday.
        print(f'1M Shibor 来源失败，仅可用历史文件中同日的真实利率：{exc}', file=sys.stderr, flush=True)
        if not rates:
            return 1
        rate_error = True
    else:
        rate_error = False
    if not rates:
        print('区间内没有 1M Shibor 观测，不能计算；历史文件未改动。')
        return 0
    slices = stage / 'sources'
    slices.mkdir()
    changed = False
    failed = rate_error
    for market in LISTED:
        first = max(start, LISTED[market])
        if first > end:
            continue
        print(f'读取 {market}: {first}..{end}', flush=True)
        # Isolate each source: a failed market must not discard the other markets or publish half a slice.
        market_stage = stage / market
        market_stage.mkdir()
        try:
            updated = merge_market(market, first, end, tables[market], rates, cache, slices, market_stage)
        except (OSError, ValueError, KeyError, BadZipFile, csv.Error, EOFError) as exc:
            failed = True
            print(f'{market} 未发布，保留原历史：{exc}', file=sys.stderr, flush=True)
            continue
        if updated:
            for path in market_stage.iterdir():
                path.replace(stage / path.name)
            changed = True
    if changed:
        publish(stage, tables)
        print('已合并逐日 CSV、期权链，重建 HTML 和下载包。')
    else:
        print('无新取得的交易日；历史文件未改动。')
    return int(failed)


def main():
    yesterday = datetime.now(timezone.utc).date() - timedelta(days=1)
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--start', type=date.fromisoformat, help='含此日；默认只算 --end 指定的一天')
    parser.add_argument('--end', type=date.fromisoformat, help='含此日；默认 UTC 昨天')
    parser.add_argument('--from-chains', action='store_true', help='离线重算仓库内三只 ETF 的全部历史，不抓取行情')
    parser.add_argument('--ho-cache', type=Path, default=Path(os.environ.get('XDG_CACHE_HOME', Path.home() / '.cache'))
                        / 'ashare-etf-vix' / 'ho', help='中金所月包和交易参数缓存路径')
    args = parser.parse_args()
    if args.from_chains and (args.start or args.end):
        parser.error('--from-chains 重算全部本地历史，不能与日期范围一起使用')
    end = args.end or yesterday
    start = args.start or end
    if start > end or end > datetime.now(timezone.utc).date():
        parser.error('需要 start <= end <= UTC 今天')
    if start != end:
        logging.basicConfig(level=logging.INFO, format='%(message)s')
    # Same lock for manual and scheduled runs, regardless of cache configuration.
    lock = os.open(ROOT, os.O_RDONLY | os.O_DIRECTORY)
    try:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            parser.exit(1, '此仓库已有更新任务运行。\n')
        with TemporaryDirectory(dir=ROOT, prefix='.vix30-') as tmp:
            if args.from_chains:
                rebuild_from_chains(Path(tmp))
                return 0
            args.ho_cache.mkdir(parents=True, exist_ok=True)
            return update(start, end, args.ho_cache, Path(tmp))
    finally:
        os.close(lock)


if __name__ == '__main__':
    sys.exit(main())
