#!/usr/bin/env python3
"""从单只 ETF 的同步标准合约盘口截面复算 QVIX。默认每个时间戳一行；--ohlc 按日汇总所给样本。"""
import argparse
import csv
import math
import sys
from datetime import date, datetime
from itertools import groupby
from pathlib import Path

from etf_vix30 import LISTING_DATES, sessions
from qvix import estimate


REQUIRED = {'timestamp', 'etf', 'expiry', 'strike', 'cp', 'volume', 'bid', 'ask', 'last', 'prev_settle'}
POINT_FIELDS = ('timestamp', 'etf', 'qvix_estimate_pct', 'status', 'short_expiry', 'long_expiry',
                'short_strikes', 'long_strikes', 'shibor_1m_pct')
BAR_FIELDS = ('trade_date', 'etf', 'sampled_open', 'sampled_high', 'sampled_low', 'sampled_close',
              'valid_snapshots', 'total_snapshots')


def price(value):
    if not value:
        return None
    n = float(value)
    if not 0 <= n < math.inf:
        raise ValueError(f'无效价格: {value}')
    return n or None  # 0 in a quote field is not an actionable price.


def sse_mark(row):
    """SSE iVX contract price rules. A missing base price is unknown, not zero."""
    halted = row.get('halted', '0')
    if halted == '1':
        return price(row.get('virtual_price')) or price(row.get('pre_halt_price'))
    if halted != '0':
        raise ValueError('halted 必须为 0 或 1')
    volume = int(row['volume'])
    if volume < 0:
        raise ValueError('当日累计成交量不能为负')
    bid, ask = price(row['bid']), price(row['ask'])
    last = price(row['last']) if volume else None
    if bid is not None and ask is not None:
        if bid > ask:
            raise ValueError(f'买价高于卖价: {bid}, {ask}')
        if last is not None and bid <= last <= ask:
            return last
        return (bid + ask) / 2 if not volume or last is not None else None
    base = last if volume else price(row['prev_settle'])
    if base is None:
        return None
    if bid is not None:
        return max(base, bid)
    if ask is not None:
        return min(base, ask)
    return base


def snapshot_points(stream, market, rates):
    rows = csv.DictReader(stream)
    if missing := REQUIRED.difference(rows.fieldnames or ()):
        raise ValueError(f'缺少盘口列: {sorted(missing)}')
    previous = None
    for asof, snapshot in groupby(rows, lambda r: datetime.fromisoformat(r['timestamp'])):
        if asof.tzinfo is not None or previous is not None and asof <= previous:
            raise ValueError('timestamp 应为北京时间（不带时区），截面必须按时间递增')
        day = asof.date()
        if day < LISTING_DATES[market]:
            raise ValueError(f'{day}: {market} 期权尚未上市')
        books = {}
        for row in snapshot:
            expiry, k, cp = date.fromisoformat(row['expiry']), float(row['strike']), row['cp']
            if row['etf'] != market or expiry < day or not 0 < k < math.inf or cp not in ('C', 'P'):
                raise ValueError(f'无效合约: {row}')
            pair = books.setdefault(expiry, {}).setdefault(k, {})
            if cp in pair:
                raise ValueError(f'{asof} {expiry}/{k}/{cp}: 截面档位重复，不能混入调整合约')
            pair[cp] = sse_mark(row)
        yield dict(estimate(asof, books, rates.get(day)), timestamp=asof.isoformat(), etf=market)
        previous = asof


def sampled_bars(points):
    for day, observations in groupby(points, lambda p: p['trade_date']):
        high = low = opening = closing = None
        count = valid = 0
        for p in observations:
            closing = p.get('qvix_estimate_pct')
            if not count:
                opening = closing
            count += 1
            if closing is not None:
                high = closing if high is None else max(high, closing)
                low = closing if low is None else min(low, closing)
                valid += 1
        yield dict(trade_date=day, etf=p['etf'], sampled_open=opening, sampled_high=high, sampled_low=low,
                   sampled_close=closing, valid_snapshots=valid, total_snapshots=count)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('market', choices=LISTING_DATES)
    parser.add_argument('quotes', type=Path, help='每时间戳为完整截面，只含所选 ETF 的标准期权')
    parser.add_argument('--reference', type=Path, help='trade_date,shibor_1m_pct 逐日表，默认取本 ETF 的逐日表')
    parser.add_argument('--ohlc', action='store_true', help='输出所给截面指数值的 OHLC，不是各合约 OHLC 的组合')
    args = parser.parse_args()
    try:
        rates = sessions(args.reference or Path(f'{args.market}_vix30_daily.csv'), None, None)
        with args.quotes.open(encoding='utf-8-sig', newline='') as stream:
            points = snapshot_points(stream, args.market, rates)
            writer = csv.DictWriter(sys.stdout, BAR_FIELDS if args.ohlc else POINT_FIELDS, extrasaction='ignore')
            writer.writeheader()
            writer.writerows(sampled_bars(points) if args.ohlc else points)
    except (OSError, ValueError, csv.Error) as exc:
        parser.exit(1, f'{exc}\n')


if __name__ == '__main__':
    main()
