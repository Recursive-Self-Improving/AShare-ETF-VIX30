"""Synchronized ETF quotes and sampled OHLC of the calculated index."""
import csv, math
from datetime import datetime
from itertools import groupby
from .calculations.etf import estimate
from .chains import contract_slot
from .markets import LISTING_DATES, TERM_FIELDS

REQUIRED = {'timestamp', 'etf', 'expiry', 'strike', 'cp', 'volume', 'bid', 'ask', 'last', 'prev_settle'}
POINT_FIELDS = ('timestamp', 'etf', 'qvix_estimate_pct', 'status', *TERM_FIELDS)
BAR_FIELDS = ('trade_date', 'etf', 'sampled_open', 'sampled_high', 'sampled_low', 'sampled_close',
              'valid_snapshots', 'total_snapshots')

def price(value):
    n = float(value or 0)
    if not 0 <= n < math.inf: raise ValueError(f'无效价格: {value}')
    return n or None  # Zero indicates an absent quote.

def sse_mark(row):
    halted = row.get('halted', '0')
    if halted == '1':
        return price(row.get('virtual_price')) or price(row.get('pre_halt_price'))
    if halted != '0': raise ValueError('halted 必须为 0 或 1')
    volume = int(row['volume'])
    if volume < 0: raise ValueError('当日累计成交量不能为负')
    bid, ask = price(row['bid']), price(row['ask'])
    last = price(row['last']) if volume else None
    if bid and ask:
        if bid > ask: raise ValueError(f'买价高于卖价: {bid}, {ask}')
        if volume and (last is None or bid <= last <= ask): return last
        return (bid + ask) / 2
    base = last if volume else price(row['prev_settle'])
    if base is None: return None
    if bid: return max(base, bid)
    return min(base, ask) if ask else base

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
            if row['etf'] != market: raise ValueError(f'无效合约: {row}')
            _, _, side, pair = contract_slot(books, day, row)
            pair[side] = sse_mark(row)
        yield dict(estimate(asof, books, rates.get(day)), timestamp=asof.isoformat(), etf=market)
        previous = asof

def sampled_bars(points):
    for day, observations in groupby(points, lambda p: p['trade_date']):
        high = low = None
        valid = 0
        for count, point in enumerate(observations, 1):
            close = point.get('qvix_estimate_pct')
            if count == 1: opening = close
            if close is None: continue
            high = close if high is None else max(high, close)
            low = close if low is None else min(low, close)
            valid += 1
        yield dict(trade_date=day, etf=point['etf'], sampled_open=opening, sampled_high=high, sampled_low=low,
                   sampled_close=close, valid_snapshots=valid, total_snapshots=count)
