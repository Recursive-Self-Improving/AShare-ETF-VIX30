#!/usr/bin/env python3
"""补齐各市场最近有效读数以来的已收盘交易日；显式指定日期时重取该日或区间。"""
import argparse
import csv
import fcntl
import filecmp
import gzip
import heapq
import io
import logging
import math
import os
import shutil
import sys
from collections import Counter
from contextlib import ExitStack
from datetime import date, datetime, timedelta
from itertools import groupby
from pathlib import Path
from tempfile import TemporaryDirectory
from zipfile import BadZipFile, ZIP_DEFLATED, ZIP_STORED, ZipFile, ZipInfo

import etf_vix30
import ho_vix30
from fetch_chinext import coverage_path
from qvix import CLOSE
from vix_reports import write_reports

ROOT = Path(__file__).resolve().parent
LISTED = {'ho': ho_vix30.LISTED, **etf_vix30.LISTING_DATES}
BUNDLE = 'etf_volatility_bundle.zip'
REPORTS = ('three_markets_vix30.csv', 'three_markets_vix30.html', 'ho_vix30.html')
SOURCES = ('README.md', 'ho_vix30.py', 'fetch_chinext.py', 'fetch_sse_etf.py', 'etf_vix30.py',
           'qvix.py', 'qvix_snapshots.py', 'qvix_compare.py', 'vix_reports.py', 'vix_chart.js', 'update_vix30.py')
DAY = timedelta(days=1)
AUTO_DAYS = 30  # Calendar days, including the cutoff. Explicit backfills have no such limit.
ETF_PRICES = {'qvix_estimate_pct': 'close', 'legacy_vix30_pct': 'settle'}
HO_REQUIRED = ('vix30_pct', 'near_atm_iv30_pct')
HO_NEAREST = ('nearest_term_vix_pct', 'nearest_term_atm_iv_pct')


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


def has_reading(row, field):
    try:
        return 0 < float(row[field]) < math.inf
    except (KeyError, TypeError, ValueError):
        return False


def tail_starts(market, table, end):
    """First writable date of each required series, not the start of the shared fetch."""
    floor = max(LISTED[market], end - (AUTO_DAYS - 1) * DAY)
    required = HO_REQUIRED if market == 'ho' else ETF_PRICES
    starts = {}
    day = end
    while day >= floor:
        if day.weekday() < 5 and (row := table.get(day.isoformat())):
            for field in required:
                if field not in starts and has_reading(row, field):
                    starts[field] = day + DAY
            if len(starts) == len(required):
                return starts
        day -= DAY
    pending = sorted(set(required) - starts.keys())
    if floor <= end:
        print(f'{market}: {", ".join(pending)} 在最近 {AUTO_DAYS} 个自然日内无有效值；'
              f'自动更新止于回溯下限 {floor}，更早请指定 --start。', flush=True)
    starts.update(dict.fromkeys(pending, floor))
    return starts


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


def _pinned_session(archived, fresh, keep):
    """Join complementary prices only when contract codes and option slots agree for the whole date."""
    other = 'settle' if keep == 'close' else 'close'
    quotes = {}
    slot_by_code = {}
    for rows, price, blank in ((archived, keep, other), (fresh, other, keep)):
        seen = set()
        for row in rows:
            slot = row['expiry'], float(row['strike']), row['cp']
            code = row['contract_code']
            if slot in seen or slot_by_code.setdefault(code, slot) != slot:
                return None
            seen.add(slot)
            prior = quotes.get(slot)
            if prior is None:
                row[blank] = ''  # One-sided contract: no quote from the other source.
                quotes[slot] = row
            elif prior['contract_code'] != code:
                return None
            else:
                prior[price] = row[price]
    return quotes.values()


def pin_prices(old_chain, chain, protected, table):
    """Stage complete, unambiguous sessions; return dates whose ledger, chain and coverage must stay intact."""
    old = {day: [] for day in protected}
    if old_chain.is_file():
        with open_slice(old_chain) as stream:
            for row in csv.DictReader(stream):
                if (saved := old.get(row['trade_date'])) is not None:
                    saved.append(row)

    conflicts = set()
    patched = chain.with_suffix('.pinned.gz')
    with open_slice(chain) as src, gzip.open(patched, 'wt', encoding='utf-8', newline='') as dest:
        reader = csv.DictReader(src)
        writer = csv.DictWriter(dest, reader.fieldnames, lineterminator='\n')
        writer.writeheader()
        for day, rows in groupby(reader, key=lambda r: r['trade_date']):
            saved = old.get(day)
            field = protected.get(day)
            if field is None or (not saved and has_reading(table.get(day, {}), field)):
                # Without archived inputs, fresh quotes must reproduce any published value below.
                writer.writerows(rows)
                continue
            pinned = _pinned_session(saved, rows, ETF_PRICES[field])
            if pinned is None:
                conflicts.add(date.fromisoformat(day))
                print(f'{chain.name} {day}: 合约代码与档位冲突，保留该日原记录。', file=sys.stderr)
            else:
                writer.writerows(pinned)
    patched.replace(chain)
    return conflicts


def text_record(fields, row):
    return {k: str(row[k]) if row.get(k) is not None else '' for k in fields}


def write_ledger(path, fields, table):
    with path.open('w', encoding='utf-8-sig', newline='') as data:
        writer = csv.DictWriter(data, fields)
        writer.writeheader()
        writer.writerows(table[d] for d in sorted(table))


def merge_market(market, first, end, table, rates, cache, slices, stage, *, targets=None):
    fields = ho_vix30.FIELDS if market == 'ho' else etf_vix30.DAILY_FIELDS
    required = HO_REQUIRED if market == 'ho' else tuple(ETF_PRICES)
    readings = (*required, *HO_NEAREST) if market == 'ho' else required
    chain = slices / f'{market}_chain.csv.gz'
    conflicts = set()
    if market == 'ho':
        incoming = ho_vix30.fetch_days(first, end, rates, cache)
    else:
        days = etf_vix30.fetch_sessions(market, first, end, chain)
        if targets is not None:
            pins = {day.isoformat(): field for day in days if len(targets.get(day, ())) == 1
                    for field in required if field not in targets[day]}
            if pins:
                conflicts = pin_prices(ROOT / chain.name, chain, pins, table)
        incoming = etf_vix30.chain_days(market, chain, first, end, rates, days)
    seen = set()
    accepted = {}
    keep = len(conflicts)
    for row in incoming:
        day = row['trade_date']
        if not first <= day <= end or day in seen:
            raise ValueError(f'{market}: 数据源日期越界或重复 {day}')
        seen.add(day)
        wanted = required if targets is None else targets.get(day, ())
        if day.weekday() >= 5 or not wanted or day in conflicts:
            continue
        day = day.isoformat()
        record = text_record(fields, row)
        previous = table.get(day, {})
        if any(record[k] and not has_reading(record, k) for k in readings):
            raise ValueError(f'{market} {day}: 无效波动率读数')
        if targets is not None:
            protected = [k for k in required if k not in wanted]
            # A new session can have diagnostics alone if both series are due. An incidental
            # result from outside its own tail must not create or replace a historical row.
            if (previous or protected) and not any(has_reading(record, k) for k in wanted):
                keep += 1
                continue
            if market != 'ho' and any(bool(record[k]) != has_reading(previous, k) or
                                      (record[k] and float(record[k]) != float(previous[k])) for k in protected):
                print(f'{market} {day}: 期权链无法复现保留列，保留原日线及行情。', file=sys.stderr)
                keep += 1
                continue
            if market == 'ho':
                for field, nearest in zip(HO_REQUIRED, HO_NEAREST):
                    if field in protected:
                        record[field] = record[nearest] = ''  # Restore published values below, never new ones.
                if 'vix30_pct' in protected:
                    for k in ('status', 'short_expiry', 'long_expiry', 'short_strikes', 'long_strikes'):
                        record[k] = previous.get(k, '')
                if (previous.get('nearest_dte') != record['nearest_dte']
                        and any(has_reading(previous, k) for k in HO_NEAREST)):
                    for k in ('nearest_dte', *HO_NEAREST):
                        record[k] = previous[k]
            for k in readings:
                if has_reading(previous, k):
                    record[k] = previous[k]
        # A failed / partial download must not erase an already published observation.
        lost_reading = any(has_reading(previous, k) and not has_reading(record, k) for k in readings)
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
    write_ledger(stage / ledger_name(market), fields, table)
    return True


def build_bundle(stage):
    names = (*SOURCES, *(ledger_name(m) for m in LISTED), *(f'{m}_chain.csv.gz' for m in etf_vix30.LISTING_DATES),
             '159915_chain_coverage.csv', *REPORTS)
    with ZipFile(stage / BUNDLE, 'w') as bundle:
        for name in names:
            path = stage / name if (stage / name).is_file() else ROOT / name
            if not path.is_file() and name not in SOURCES:  # Market not published yet on a fresh install.
                continue
            info = ZipInfo(name)  # Fixed timestamps: repeating a day does not churn the bundle.
            info.compress_type = ZIP_STORED if name.endswith('.gz') else ZIP_DEFLATED
            with path.open('rb') as source, bundle.open(info, 'w') as dest:
                shutil.copyfileobj(source, dest)


def publish(stage, tables):
    write_reports(stage, tables)
    build_bundle(stage)
    for path in sorted((p for p in stage.iterdir() if p.is_file()), key=lambda p: p.name == BUNDLE):
        dest = ROOT / path.name
        if not dest.is_file() or not filecmp.cmp(path, dest, shallow=False):
            path.replace(dest)


def rebuild_from_chains(stage):
    """Recompute all ETF ledgers from dated inputs offline; never infer ETF sessions from HO."""
    tables = {'ho': load_ledger(ROOT / ledger_name('ho'))}
    for market, first in etf_vix30.LISTING_DATES.items():
        ledger = ledger_name(market)
        rates = etf_vix30.sessions(ROOT / ledger, first, None)
        rows = etf_vix30.chain_days(market, ROOT / f'{market}_chain.csv.gz', first, date.max, rates, rates)
        table = {str(row['trade_date']): text_record(etf_vix30.DAILY_FIELDS, row) for row in rows}
        write_ledger(stage / ledger, etf_vix30.DAILY_FIELDS, table)
        tables[market] = table
    publish(stage, tables)
    print('已从本地期权链重算三只 ETF 的 QVIX 收盘估计、对照表、图表和下载包。')


def update(start, end, cache, stage):
    tables = {m: load_ledger(ROOT / ledger_name(m)) for m in LISTED}
    tails = {m: tail_starts(m, t, end) for m, t in tables.items()} if start is None else {}
    starts = {m: min(tails[m].values()) if tails else max(start, listed)
              for m, listed in LISTED.items()}
    start = min(starts.values())
    if start > end or (start.weekday() >= 5 and start + (7 - start.weekday()) * DAY > end):
        print('没有待更新的已收盘日期；未改动文件。')
        return 0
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
    rates = {d: r for d, r in rates.items() if d.weekday() < 5 and math.isfinite(r)}
    if not rates:
        print('区间内没有 1M Shibor 观测，不能计算；历史文件未改动。')
        return 0
    slices = stage / 'sources'
    slices.mkdir()
    changed = False
    failed = rate_error
    for market, first in starts.items():
        last = end
        market_rates = rates
        targets = None  # Explicit backfill may correct either series throughout the requested range.
        if tails:
            # Observed rates bound what can be valued. Only dated market data below establishes a session.
            market_rates = {d: r for d, r in rates.items() if first <= d <= end}
            if not market_rates:
                continue
            first, last = min(market_rates), max(market_rates)
            targets = {}
            for day in market_rates:
                previous = tables[market].get(day.isoformat(), {})
                targets[day] = {k for k, begin in tails[market].items()
                                if begin <= day and not has_reading(previous, k)}
                if previous.get('shibor_1m_pct') and (
                        len(targets[day]) < len(tails[market]) or
                        (market == 'ho' and any(has_reading(previous, k) for k in HO_NEAREST))):
                    market_rates[day] = float(previous['shibor_1m_pct'])
        if first > last:
            continue
        print(f'读取 {market}: {first}..{last}', flush=True)
        # Isolate each source: a failed market must not discard the other markets or publish half a slice.
        market_stage = stage / market
        market_stage.mkdir()
        try:
            updated = merge_market(market, first, last, tables[market], market_rates, cache, slices,
                                   market_stage, targets=targets)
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
        publish(stage, tables)
        print('已合并逐日 CSV、期权链，重建 HTML 和下载包。')
    else:
        print('无新取得的交易日；历史文件未改动。')
    return int(failed)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--start', type=date.fromisoformat, help='含此日；不限自动回溯窗口')
    parser.add_argument('--end', type=date.fromisoformat, help='含此日；只指定 --end 时仅重取该日')
    parser.add_argument('--from-chains', action='store_true', help='离线重算仓库内三只 ETF 的全部历史，不抓取行情')
    parser.add_argument('--ho-cache', type=Path, default=Path(os.environ.get('XDG_CACHE_HOME', Path.home() / '.cache'))
                        / 'ashare-etf-vix' / 'ho', help='中金所月包和交易参数缓存路径')
    args = parser.parse_args()
    if args.from_chains and (args.start or args.end):
        parser.error('--from-chains 重算全部本地历史，不能与日期范围一起使用')
    now = datetime.now(ho_vix30.BEIJING)
    cutoff = now.date() if now.time() >= CLOSE else now.date() - DAY
    start = args.start if args.start else args.end  # No dates: choose each market's own tail under the lock.
    if (args.end and args.end > now.date()) or (start and start > (args.end or now.date())):
        parser.error('需要 start <= end <= 北京时间今天')
    end = min(args.end or cutoff, cutoff)
    end -= max(0, end.weekday() - 4) * DAY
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
