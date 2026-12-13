"""Parse normalized ETF chains and join them to that ETF's own calendar and coverage."""
from __future__ import annotations

import csv
import heapq
import math
from collections import Counter
from collections.abc import Iterable, Iterator, Mapping
from dataclasses import dataclass, field
from datetime import date
from operator import itemgetter
from pathlib import Path

from .calculations.etf import daily
from .files import open_slice
from .markets import COVERAGE_MARKETS, coverage_path

Strips = dict[date, dict[float, dict[str, float | None]]]


class UnsortedChainError(ValueError):
    """A session already emitted by the streaming reader may be incomplete."""


@dataclass
class Session:
    """A missing close still occupies its contract slot and counts toward the chain size."""
    closes: Strips = field(default_factory=dict)
    settlements: Strips = field(default_factory=dict)
    count: int = 0

    def add(self, day: date, row: dict, *, with_settlements: bool) -> None:
        expiry = date.fromisoformat(row['expiry'])
        if expiry < day:
            raise ValueError(f'{day}: 合约 {row["contract_code"]} 已到期')
        k, cp = float(row['strike']), row['cp']
        close = float(row['close']) if row.get('close') else None
        if cp not in ('C', 'P') or not 0 < k < math.inf or (close is not None and not 0 < close < math.inf):
            raise ValueError(f'无效标准合约行情: {row}')
        pair = self.closes.setdefault(expiry, {}).setdefault(k, {})
        if cp in pair:
            raise ValueError(f'{day}/{expiry}/{k}/{cp}: 重复档位，请核对标的及调整合约')
        pair[cp] = close
        self.count += 1
        if with_settlements and row.get('settle'):
            settle = float(row['settle'])
            if not 0 < settle < math.inf:
                raise ValueError(f'无效标准合约结算价: {row}')
            self.settlements.setdefault(expiry, {}).setdefault(k, {})[cp] = settle


def _sessions(path: Path, start: date, end: date, *, ordered: bool,
              with_settlements: bool) -> Iterator[tuple[date, Session]]:
    """Stream ordered repository files. A caller-supplied CSV may interleave dates."""
    pending: dict[date, Session] = {}
    previous = None
    with open_slice(path) as stream:
        reader = csv.DictReader(stream)
        fields = reader.fieldnames or ()
        if 'close' not in fields and not (with_settlements and 'settle' in fields):
            raise ValueError(f'{path}: 缺少 close 列；不能用结算价复算 QVIX 收盘')
        for row in reader:
            day = date.fromisoformat(row['trade_date'])
            if not start <= day <= end:
                continue
            if day != previous:
                if ordered and previous is not None:
                    if day < previous:
                        raise UnsortedChainError(f'{path}: 行情未按交易日排序 {day}')
                    yield previous, pending.pop(previous)
                session = pending.setdefault(day, Session())
                previous = day
            session.add(day, row, with_settlements=with_settlements)
    yield from pending.items()


def read_chain(path, start, end, *, settlements=None):
    """Materialized close books and counts for callers of the original Python interface."""
    books = {}
    contracts: Counter[date] = Counter()
    for day, session in _sessions(path, start, end, ordered=False, with_settlements=settlements is not None):
        books[day] = session.closes
        contracts[day] = session.count
        if settlements is not None and session.settlements:
            for expiry, strip in session.settlements.items():
                target = settlements.setdefault(day, {}).setdefault(expiry, {})
                for strike, pair in strip.items():
                    target.setdefault(strike, {}).update(pair)
    return books, contracts


def listed_strips(path: Path) -> dict[date, dict[date, int]]:
    result: dict[date, dict[date, int]] = {}
    with path.open(encoding='utf-8-sig', newline='') as f:
        for r in csv.DictReader(f):
            day, expiry = date.fromisoformat(r['trade_date']), date.fromisoformat(r['expiry'])
            result.setdefault(day, {})[expiry] = int(r['listed_standard_contracts'])
    return result


def daily_rows(etf: str, chain: Path, start: date, end: date, rates: Mapping[date, float | None],
               days: Iterable[date], *, ordered: bool) -> Iterator[dict]:
    coverage = coverage_path(chain)
    listed = listed_strips(coverage) if etf in COVERAGE_MARKETS and coverage.is_file() else {}
    calendar = set(days) | {day for day in listed if start <= day <= end}
    books = _sessions(chain, start, end, ordered=ordered, with_settlements=True)
    if not ordered:
        books = iter(sorted(books, key=itemgetter(0)))
    # Stable merge places the observed session before its empty calendar placeholder.
    placeholders = ((day, Session()) for day in sorted(calendar))
    previous = None
    for day, session in heapq.merge(books, placeholders, key=itemgetter(0)):
        if day == previous:
            continue
        yield daily(etf, day, session.closes, session.settlements, listed.get(day, {}),
                    rates.get(day), session.count)
        previous = day


def chain_days(etf, chain, start, end, rates, days=()):
    yield from daily_rows(etf, chain, start, end, rates, days, ordered=False)
