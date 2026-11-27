#!/usr/bin/env python3
"""Update yesterday (UTC), or backfill the inclusive --start/--end dates without dropping existing history."""
import argparse
import csv
import fcntl
import filecmp
import gzip
import heapq
import io
import logging
import os
import shutil
import sys
from collections import Counter
from contextlib import ExitStack
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
from zipfile import BadZipFile, ZIP_DEFLATED, ZIP_STORED, ZipFile, ZipInfo

import etf_vix30
import ho_vix30
from fetch_chinext import coverage_path
from vix_reports import MARKETS, METRICS, write_reports

ROOT = Path(__file__).resolve().parent
LISTED = {'ho': ho_vix30.LISTED, **etf_vix30.LISTING_DATES}
BUNDLE = 'etf_volatility_bundle.zip'
REPORTS = ('three_markets_vix30.csv', 'three_markets_vix30.html', 'ho_vix30.html')
SOURCES = ('README.md', 'ho_vix30.py', 'fetch_chinext.py', 'fetch_star50.py', 'etf_vix30.py',
           'vix_reports.py', 'vix_chart.js', 'update_vix30.py')


def ledger_name(market):
    return f'{market}_vix30_daily.csv'


def load_ledger(path):
    rows = {}
    if path.exists():
        with path.open(encoding='utf-8-sig', newline='') as data:
            for row in csv.DictReader(data):
                day = row['trade_date']
                if day in rows:
                    raise ValueError(f'{path}: 重复交易日 {day}')
                rows[day] = row
    return rows


def open_slice(path):
    opener = gzip.open if path.suffix == '.gz' else open
    return opener(path, 'rt', encoding='utf-8-sig')


def merge_slice(old_path, new_path, output, days, *, check_counts):
    """Replace entire accepted sessions, not individual strikes. Inputs sorted by trade_date."""
    with ExitStack() as stack:
        new = stack.enter_context(open_slice(new_path))
        header = new.readline()
        if not header.startswith('trade_date,'):
            raise ValueError(f'{new_path}: 无效的行情表头')
        old = ()
        if old_path.is_file():
            old = stack.enter_context(open_slice(old_path))
            if old.readline() != header:
                raise ValueError(f'{new_path}: 行情表头与历史不一致')
        raw = stack.enter_context(output.open('wb'))
        if output.suffix == '.gz':
            raw = stack.enter_context(gzip.GzipFile(filename='', fileobj=raw, mode='wb', mtime=0))
        stream = stack.enter_context(io.TextIOWrapper(raw, encoding='utf-8', newline='\n'))
        stream.write(header)
        counts = Counter()

        def fresh():
            for line in new:
                day = line[:10]  # Normalized chains and coverage both start with ISO date.
                if day in days:
                    counts[day] += 1
                    yield line

        retained = (line for line in old if line[:10] not in days)
        stream.writelines(heapq.merge(retained, fresh(), key=lambda line: line[:10]))
        if check_counts and counts != days:
            raise ValueError(f'{new_path}: 合约行数与逐日统计不一致')


def merge_market(market, first, end, table, rates, cache, slices, stage):
    fields = ho_vix30.FIELDS if market == 'ho' else etf_vix30.DAILY_FIELDS
    chain = slices / f'{market}_chain.csv.gz'
    incoming = (ho_vix30.fetch_days(first, end, rates, cache) if market == 'ho'
                else etf_vix30.fetch_days(market, first, end, rates, chain))
    accepted = {}
    keep = 0
    for row in incoming:
        day = row['trade_date']
        if not first <= day <= end or day.isoformat() in accepted:
            raise ValueError(f'{market}: 数据源日期越界或重复 {day}')
        day = day.isoformat()
        record = {k: str(row[k]) if row.get(k) is not None else '' for k in fields}
        previous = table.get(day, {})
        # A failed / partial download must not erase an already published observation.
        lost_reading = any(previous.get(k) and not record[k]
                           for k in (*METRICS, 'nearest_term_vix_pct', 'nearest_term_atm_iv_pct'))
        lost_chain = int(previous.get('standard_contracts') or 0) > 0 and not int(record.get('standard_contracts') or 0)
        if lost_reading or lost_chain:
            keep += 1
            continue
        accepted[day] = record
    print(f'{market} {first}..{end}: {len(accepted)} 个交易日，保留原值 {keep} 日；'
          f'{dict(Counter(r["status"] for r in accepted.values()))}', flush=True)
    if not accepted:
        return False
    if market != 'ho':
        counts = {d: int(r['standard_contracts']) for d, r in accepted.items() if int(r['standard_contracts'] or 0)}
        if counts:
            merge_slice(ROOT / chain.name, chain, stage / chain.name, counts, check_counts=True)
            if market == '159915':
                coverage = coverage_path(chain)
                merge_slice(ROOT / coverage.name, coverage, stage / coverage.name, counts, check_counts=False)
    table.update(accepted)
    with (stage / ledger_name(market)).open('w', encoding='utf-8-sig', newline='') as data:
        writer = csv.DictWriter(data, fields)
        writer.writeheader()
        writer.writerows(table[d] for d in sorted(table))
    return True


def build_bundle(stage):
    names = (*SOURCES, *(ledger_name(m) for m in MARKETS), '159915_chain.csv.gz', '159915_chain_coverage.csv',
             '588000_chain.csv.gz', *REPORTS)
    with ZipFile(stage / BUNDLE, 'w') as bundle:
        for name in names:
            path = stage / name if (stage / name).is_file() else ROOT / name
            if not path.is_file() and name not in SOURCES:  # Market not published yet on a fresh install.
                continue
            info = ZipInfo(name)  # Fixed timestamps: repeating a day does not churn the bundle.
            info.compress_type = ZIP_STORED if name.endswith('.gz') else ZIP_DEFLATED
            with path.open('rb') as source, bundle.open(info, 'w') as dest:
                shutil.copyfileobj(source, dest)


def update(start, end, cache, stage):
    start = max(start, min(LISTED.values()))
    if start > end or (start.weekday() >= 5 and start + timedelta(days=7 - start.weekday()) > end):
        print('区间在上市前或只含周末；未改动文件。')
        return 0
    tables = {m: load_ledger(ROOT / ledger_name(m)) for m in MARKETS}
    rates = {date.fromisoformat(d): float(r['shibor_1m_pct']) for table in tables.values()
             for d, r in table.items() if r['shibor_1m_pct'] and str(start) <= d <= str(end)}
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
    for market in MARKETS:
        first = max(start, LISTED[market])
        if first > end:
            continue
        print(f'读取 {market}: {first}..{end}', flush=True)
        # Isolate each source: a failed market must not discard the other markets or publish half a slice.
        market_stage = stage / market
        market_stage.mkdir()
        try:
            updated = merge_market(market, first, end, tables[market], rates, cache, slices, market_stage)
        except (OSError, ValueError, KeyError, BadZipFile) as exc:
            failed = True
            print(f'{market} 未发布，保留原历史：{exc}', file=sys.stderr, flush=True)
            tables[market] = load_ledger(ROOT / ledger_name(market))
            continue
        if updated:
            for path in market_stage.iterdir():
                path.replace(stage / path.name)
            changed = True
    if changed:
        write_reports(stage, tables)
        build_bundle(stage)
        outputs = sorted((p for p in stage.iterdir() if p.is_file()), key=lambda p: p.name == BUNDLE)
        for path in outputs:
            dest = ROOT / path.name
            if not dest.is_file() or not filecmp.cmp(path, dest, shallow=False):
                path.replace(dest)
        print('已合并逐日 CSV、期权链，重建 HTML 和下载包。')
    else:
        print('无新取得的交易日；历史文件未改动。')
    return int(failed)


def main():
    yesterday = datetime.now(timezone.utc).date() - timedelta(days=1)
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--start', type=date.fromisoformat, help='含此日；默认只算 --end 指定的一天')
    parser.add_argument('--end', type=date.fromisoformat, default=yesterday, help='含此日；默认 UTC 昨天')
    parser.add_argument('--ho-cache', type=Path, default=Path(os.environ.get('XDG_CACHE_HOME', Path.home() / '.cache'))
                        / 'ashare-etf-vix' / 'ho', help='中金所月包和交易参数缓存路径')
    args = parser.parse_args()
    start = args.start or args.end
    if start > args.end or args.end > datetime.now(timezone.utc).date():
        parser.error('需要 start <= end <= UTC 今天')
    if start != args.end:
        logging.basicConfig(level=logging.INFO, format='%(message)s')
    args.ho_cache.mkdir(parents=True, exist_ok=True)
    # Same lock for manual and scheduled runs, regardless of cache configuration.
    lock = os.open(ROOT, os.O_RDONLY | os.O_DIRECTORY)
    try:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            parser.exit(1, '此仓库已有更新任务运行。\n')
        with TemporaryDirectory(dir=ROOT, prefix='.vix30-') as tmp:
            return update(start, args.end, args.ho_cache, Path(tmp))
    finally:
        os.close(lock)


if __name__ == '__main__':
    sys.exit(main())
