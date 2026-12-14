"""Read ETF contracts once per session, including unpriced contracts and calendar gaps."""
from __future__ import annotations
import csv, math
from collections import Counter, defaultdict
from datetime import date
from pathlib import Path
from .calculations.etf import daily
from .files import open_slice, records
from .markets import COVERAGE_MARKETS, coverage_path

class UnsortedChainError(ValueError):
    """An earlier session may need to be repriced with late contracts."""

def contract_slot(books, day, row):
    expiry, strike, side = date.fromisoformat(row['expiry']), float(row['strike']), row['cp']
    if expiry < day or side not in ('C', 'P') or not 0 < strike < math.inf:
        raise ValueError(f'{day}: 无效标准合约行情: {row}')
    pair = books.setdefault(expiry, {}).setdefault(strike, {})
    if side in pair: raise ValueError(f'{day}/{expiry}/{strike}/{side}: 重复档位，请核对标的及调整合约')
    return expiry, strike, side, pair

def _price(row, column):
    if not row.get(column): return None
    price = float(row[column])
    if not 0 < price < math.inf: raise ValueError(f'无效标准合约 {column}: {row}')
    return price

def _sessions(path, start, end, *, ordered, with_settlements=True):
    pending, previous = defaultdict(lambda: ({}, {})), None
    with open_slice(path) as stream:
        reader = csv.reader(stream)
        fields = next(reader, ())
        if 'close' not in fields and not (with_settlements and 'settle' in fields):
            raise ValueError(f'{path}: 缺少 close 列；不能用结算价复算 QVIX 收盘')
        for values in filter(None, reader):
            row = dict(zip(fields, values))
            day = date.fromisoformat(row['trade_date'])
            if not start <= day <= end: continue
            if ordered and previous and day != previous:
                if day < previous:
                    raise UnsortedChainError(f'{path}: 行情未按交易日排序 {day}')
                yield previous, pending.pop(previous)
            previous = day
            closes, settlements = pending[day]
            expiry, strike, side, pair = contract_slot(closes, day, row)
            pair[side] = _price(row, 'close')
            if with_settlements and (settle := _price(row, 'settle')) is not None:
                settlements.setdefault(expiry, {}).setdefault(strike, {})[side] = settle
    yield from pending.items()

def _count(books):
    return sum(len(pair) for strip in books.values() for pair in strip.values())

def read_chain(path, start, end, *, settlements=None):
    books, counts = {}, Counter()
    for day, (closes, marks) in _sessions(path, start, end, ordered=False, with_settlements=settlements is not None):
        books[day], counts[day] = closes, _count(closes)
        for expiry, strip in marks.items():
            target = settlements.setdefault(day, {}).setdefault(expiry, {})
            for strike, pair in strip.items():
                target.setdefault(strike, {}).update(pair)
    return books, counts

def listed_strips(path: Path) -> dict[date, dict[date, int]]:
    listed = {}
    for r in records(path):
        day, expiry = date.fromisoformat(r['trade_date']), date.fromisoformat(r['expiry'])
        listed.setdefault(day, {})[expiry] = int(r['listed_standard_contracts'])
    return listed

def daily_rows(etf, chain, start, end, rates, days, *, ordered):
    coverage = coverage_path(chain)
    listed = listed_strips(coverage) if etf in COVERAGE_MARKETS and coverage.is_file() else {}
    def price(day, closes, settlements):
        return daily(etf, day, closes, settlements, listed.get(day, {}), rates.get(day), _count(closes))
    # Finish checking the chain before consuming a one-shot calendar or emitting results.
    rows = {day: price(day, *books) for day, books in _sessions(chain, start, end, ordered=ordered)}
    calendar = set(days) | {day for day in listed if start <= day <= end}
    for day in sorted(rows.keys() | calendar):
        yield rows[day] if day in rows else price(day, {}, {})

def chain_days(etf, chain, start, end, rates, days=()):
    # A pipe cannot be replayed, even when its gzip wrapper reports seekable().
    try:
        yield from daily_rows(etf, chain, start, end, rates, days, ordered=not chain.is_fifo())
    except UnsortedChainError:
        yield from daily_rows(etf, chain, start, end, rates, days, ordered=False)
