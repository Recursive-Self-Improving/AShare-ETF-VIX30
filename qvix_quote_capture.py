#!/usr/bin/env python3
"""Archive Sina's current option books locally; compare marks at one exact vendor timestamp.

`capture YYYY-MM-DD` only requests the current Shanghai trading day, not history.
`report ARCHIVE --time HH:MM:SS` never joins files, rounds timestamps or carries quotes
forward. Equal vendor seconds are not proof of an atomic exchange snapshot. Keep
archives private and observe the source's data terms; do not redistribute raw books.
"""
import argparse
import json
import re
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, time
from decimal import Decimal
from pathlib import Path
from tempfile import mkdtemp
from urllib.request import Request, urlopen
from zoneinfo import ZoneInfo

from etf_vix30 import LISTING_DATES, sessions
from ho_vix30 import rates_by_day
from qvix import CLOSE, estimate
from qvix_snapshots import price, sse_mark


MARKETS = {'510050': 'sh510050', '159915': 'sz159915', '588000': 'sh588000'}
SHANGHAI = ZoneInfo('Asia/Shanghai')
HQ = 'https://hq.sinajs.cn/list='
ASSIGNMENT = re.compile(r'var hq_str_(\w+)="([^"\r\n]*)";')
OPTION_KEY = re.compile(r'CON_OP_[0-9]{8}')
SERIES = re.compile(r'(510050|159915|588000)([CP])([0-9]{4})([A-Z])([0-9]{5,6})')
METHODS = ('last', 'mid', 'sse_mark')


def now():
    return datetime.now(SHANGHAI)


def request(keys):
    url = HQ + ','.join(keys)
    req = Request(url, headers={'Referer': 'https://finance.sina.com.cn/',
                                'User-Agent': 'Mozilla/5.0', 'Cache-Control': 'no-cache'})
    started = now()
    with urlopen(req, timeout=12) as response:
        body = response.read().decode('gb18030')
    batch = {'url': url, 'started': started.isoformat(), 'ended': now().isoformat(), 'body': body}
    records(batch)  # Do not turn a proxy error or a truncated response into missing quotes.
    return batch


def records(batch):
    result = {}
    for line in batch['body'].splitlines():
        if not line.strip():
            continue
        match = ASSIGNMENT.fullmatch(line.strip())
        if not match or match[1] in result:
            raise ValueError(f"无效或重复新浪记录: {batch['url']}")
        result[match[1]] = match[2]
    if set(result) != set(batch['url'].removeprefix(HQ).split(',')):
        raise ValueError(f"新浪未返回请求的全部字段: {batch['url']}")
    return result


def collect(keys):
    # Small HTTPS batches in one bounded burst. Enforce source timestamps in report,
    # not request start/end or time of local receipt.
    with ThreadPoolExecutor(max_workers=4) as pool:
        return list(pool.map(request, (keys[i:i + 48] for i in range(0, len(keys), 48))))


def discovery_keys(day):
    # All three products list four delivery months within one year. Scan the horizon
    # rather than guessing fourth Wednesdays, which move for exchange holidays.
    months = [f'{year % 100:02}{month + 1:02}' for year, month in
              (divmod(day.year * 12 + day.month - 1 + n, 12) for n in range(12))]
    return [*MARKETS.values(), *(f'OP_{side}_{etf}{month}' for etf in MARKETS for month in months
                                for side in ('UP', 'DOWN'))]


def universe(discovery, day):
    sides = {}
    expected = {}
    for batch in discovery:
        for key, value in records(batch).items():
            if key in MARKETS.values():
                fields = value.split(',')
                if len(fields) < 32 or fields[30] != day.isoformat():
                    raise ValueError(f'{key}: 新浪标的行情不属于 {day}，不能归档为该交易日')
                continue
            match = re.fullmatch(r'OP_(UP|DOWN)_(\d{6})(\d{4})', key)
            if not match or match[2] not in MARKETS:
                raise ValueError(f'无效合约列表: {key}')
            section = match[2], match[3]
            cp = 'C' if match[1] == 'UP' else 'P'
            for symbol in value.strip(',').split(',') if value else ():
                if not OPTION_KEY.fullmatch(symbol) or symbol in expected:
                    raise ValueError(f'无效或重复合约: {key}/{symbol}')
                expected[symbol] = (*section, cp)
                sides.setdefault(section, set()).add(cp)
    if (set(etf for etf, _ in sides) != set(MARKETS)
            or any(cp != {'C', 'P'} for cp in sides.values())):
        raise ValueError('新浪合约列表不完整：三市场均须存在，各月份须有认购和认沽')
    return expected


def capture(day, root):
    started = now()
    if day != started.date():
        raise ValueError(f'{day}: 新浪只提供当前盘口；历史须重放当日已保存的档案')
    discovery = collect(discovery_keys(day))
    expected = universe(discovery, day)
    meta = collect([symbol.replace('CON_OP_', 'CON_SO_') for symbol in expected])
    quotes = collect(list(expected))
    archive = dict(version=1, trade_date=day.isoformat(), discovery=discovery, metadata=meta, quotes=quotes)
    # Validate the archive before writing; no prior archive is overwritten.
    chain(archive, day)
    folder = root / day.isoformat()
    folder.mkdir(parents=True, exist_ok=True)
    target = Path(mkdtemp(prefix=started.strftime('%H%M%S_'), dir=folder)) / 'sina.json'
    with target.open('x', encoding='utf-8') as stream:
        json.dump(archive, stream, ensure_ascii=False, indent=2)
    return target


def merged(batches):
    result = {}
    for batch in batches:
        for key, value in records(batch).items():
            if key in result:
                raise ValueError(f'档案包含重复合约: {key}')
            result[key] = value.split(',') if value else []
    return result


def chain(archive, day):
    if archive['version'] != 1:
        raise ValueError('不支持的归档格式')
    expected = universe(archive['discovery'], day)
    metadata = merged(archive['metadata'])
    quotes = merged(archive['quotes'])
    if set(quotes) != set(expected) or set(metadata) != {s.replace('CON_OP_', 'CON_SO_') for s in expected}:
        raise ValueError('报价和交易代码批次必须覆盖合约列表')
    books = {etf: [] for etf in MARKETS}
    expiries = {}
    excluded = {etf: Counter() for etf in MARKETS}
    for symbol, (etf, month, cp) in expected.items():
        fields = quotes[symbol]
        if fields:
            if len(fields) < 47 or (fields[36], fields[45]) != (etf, cp):
                raise ValueError(f'{symbol}: 盘口字段或标的/认购沽不一致')
            expiry = date.fromisoformat(fields[46])
            if expiry.strftime('%y%m') != month:
                raise ValueError(f'{symbol}: 盘口到期日与合约列表不一致')
            if expiries.setdefault((etf, month), expiry) != expiry:
                raise ValueError(f'{symbol}: 同到期月公布了不同到期日')
    for symbol, (etf, month, cp) in expected.items():
        meta, fields = metadata[symbol.replace('CON_OP_', 'CON_SO_')], quotes[symbol]
        known_expiry = expiries.get((etf, month))
        if known_expiry is not None and known_expiry < day:
            excluded[etf]['expired'] += 1
            continue
        if not meta:
            excluded[etf]['unknown_trade_code'] += 1
            continue
        code = meta[12] if len(meta) > 13 else ''
        match = SERIES.fullmatch(code)
        if (not match or match.groups()[:3] != (etf, cp, month)
                or len(match[5]) != (6 if etf == '159915' else 5)):
            raise ValueError(f'{symbol}: 无法核对合约交易代码 {code!r}')
        if match[4] != 'M' or (fields and fields[43] != 'M'):
            excluded[etf]['nonstandard_or_unconfirmed'] += 1
            continue
        strike = Decimal(match[5]) / 1000
        if strike <= 0 or strike != Decimal(meta[13]) or (fields and strike != Decimal(fields[7])):
            raise ValueError(f'{symbol}: 标准合约行权价不一致')
        books[etf].append((month, float(strike), cp, fields))
    for etf, rows in books.items():
        slots = set()
        for month, strike, cp, _ in rows:
            if (month, strike, cp) in slots:
                raise ValueError(f'{etf}: 标准合约档位重复 {month}/{strike}/{cp}')
            slots.add((month, strike, cp))
        if not rows or any((etf, month) not in expiries for market, month, _ in expected.values() if market == etf):
            raise ValueError(f'{etf}: 标准链或实际到期日不可用')
    return books, {key: expiry for key, expiry in expiries.items() if expiry >= day}, excluded


def source_time(fields):
    if not fields or not fields[32]:
        return None
    timestamp = datetime.fromisoformat(fields[32])
    if timestamp.tzinfo is not None:
        raise ValueError('新浪盘口时间格式变化：预期无偏移的北京时间')
    return timestamp


def source_prices(fields):
    volume = int(fields[41]) if fields[41] else None
    if volume is not None and volume < 0:
        raise ValueError('当日成交量不能为负')
    # Prices with no displayed quantity are not quotes. Use the actual level-1
    # price and size, not stale or indicative prices on an empty side.
    bid = price(fields[22]) if fields[23] and int(fields[23]) > 0 else None
    ask = price(fields[20]) if fields[21] and int(fields[21]) > 0 else None
    last = price(fields[2]) if volume else None
    mid = (bid + ask) / 2 if bid is not None and ask is not None and bid <= ask else None
    # The vendor's unknown/other states do not establish the SSE halt inputs.
    # Only apply the ordinary-state rule to the observed all-zero flags.
    mark = None
    if (volume is not None and re.fullmatch(r'E\s*00?', fields[34])
            and not (bid is not None and ask is not None and bid > ask)):
        mark = sse_mark(dict(volume=volume, bid=bid, ask=ask, last=last, prev_settle=fields[44]))
    return last, mid, mark


def market_report(etf, rows, expiries, counts, asof, rate):
    book = {expiry: {} for (market, _), expiry in expiries.items() if etf == market}
    coverage = {expiry: Counter() for expiry in book}
    timestamp_counts = Counter()
    for month, strike, cp, fields in rows:
        expiry = expiries[etf, month]
        count = coverage[expiry]
        count['standard'] += 1
        timestamp = source_time(fields)
        if timestamp is not None and timestamp.date() == asof.date():
            timestamp_counts[timestamp.time().isoformat()] += 1
        if timestamp != asof:
            continue
        count['exact_second'] += 1
        marks = source_prices(fields)
        for method, mark in zip(METHODS, marks):
            count[method] += mark is not None
        if all(mark is not None for mark in marks):
            count['common_contracts'] += 1
            book[expiry].setdefault(strike, {})[cp] = marks
    method_books = {method: {} for method in METHODS}
    differences = {}
    for expiry, strikes in book.items():
        # Keep the same contracts across marks, not just paired strikes: a quoted OTM
        # put/call contributes even when its unused ITM counterpart has another timestamp.
        coverage[expiry]['paired_contracts'] = 2 * sum(len(pair) == 2 for pair in strikes.values())
        for i, method in enumerate(METHODS):
            method_books[method][expiry] = {k: {cp: marks[i] for cp, marks in pair.items()}
                                            for k, pair in strikes.items()}
        differences[expiry.isoformat()] = mark_differences(
            [marks for pair in strikes.values() for marks in pair.values()])
    estimates = {method: estimate(asof, marks, rate) for method, marks in method_books.items()}
    return {'excluded': counts, 'source_second_counts': timestamp_counts,
            'coverage': {expiry.isoformat(): {key: coverage[expiry][key] for key in
                         ('standard', 'exact_second', *METHODS, 'common_contracts', 'paired_contracts')}
                         for expiry in sorted(coverage)},
            'price_difference_yuan_per_unit': differences, 'estimates': estimates,
            'qvix_difference_pp': {name: round(delta, 5) for name, delta in
                                   deltas([e.get('qvix_estimate_pct') for e in estimates.values()]).items()}}


def deltas(values):
    return {f'{METHODS[i]}_minus_{METHODS[j]}': values[i] - values[j]
            for i, j in ((0, 1), (0, 2), (2, 1)) if values[i] is not None and values[j] is not None}


def mark_differences(marks):
    report = {}
    for name in deltas((0, 0, 0)):
        diffs = [deltas(row)[name] for row in marks]
        if diffs:
            report[name] = {'mean': round(sum(diffs) / len(diffs), 8),
                            'mean_abs': round(sum(map(abs, diffs)) / len(diffs), 8),
                            'max_abs': round(max(map(abs, diffs)), 8)}
    return report


def report(archive, clock, reference):
    day = date.fromisoformat(archive['trade_date'])
    if (clock.tzinfo is not None or clock.microsecond
            or not (time(9, 30) <= clock <= time(11, 30) or time(13) <= clock <= CLOSE)):
        raise ValueError('仅支持连续竞价及收盘时段的北京时间整秒；00:00:00 不是收盘')
    if any(day < listed for listed in LISTING_DATES.values()):
        raise ValueError('请求日期早于三市场均已上市的首日')
    books, expiries, excluded = chain(archive, day)
    rate = (sessions(reference, day, day) if reference else rates_by_day(day, day)).get(day)
    asof = datetime.combine(day, clock)
    markets = {etf: market_report(etf, rows, expiries, excluded[etf], asof, rate)
               for etf, rows in books.items()}
    return {'timestamp': asof.isoformat(), 'timezone': str(SHANGHAI),
            'clock': 'exact_sina_source_second_not_atomic', 'shibor_1m_pct': rate,
            'collection_start': min(b['started'] for b in archive['quotes']),
            'collection_end': max(b['ended'] for b in archive['quotes']),
            'all_markets_estimable': all(all('qvix_estimate_pct' in value for value in market['estimates'].values())
                                         for market in markets.values()), 'markets': markets}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest='action', required=True)
    archiver = sub.add_parser('capture', help='save the current three-market vendor chain outside the repo')
    archiver.add_argument('day', type=date.fromisoformat)
    archiver.add_argument('--root', type=Path, default=Path.home() / '.cache' / 'qvix_quote_capture')
    replay = sub.add_parser('report', help='replay one archived source second, no forum index input')
    replay.add_argument('archive', type=Path)
    replay.add_argument('--time', type=time.fromisoformat, default=CLOSE)
    replay.add_argument('--reference', type=Path, help='CSV with trade_date and shibor_1m_pct; default: same-day Eastmoney')
    args = parser.parse_args()
    try:
        if args.action == 'capture':
            print(capture(args.day, args.root))
        else:
            archive = json.loads(args.archive.read_text(encoding='utf-8'))
            print(json.dumps(report(archive, args.time, args.reference), ensure_ascii=False, indent=2, default=str,
                             allow_nan=False))
    except (OSError, ValueError, ArithmeticError, KeyError) as exc:
        parser.exit(1, f'{exc}\n')


if __name__ == '__main__':
    main()
