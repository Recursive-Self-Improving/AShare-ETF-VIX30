"""One maturity's variance swap and fixed-30-day settlement interpolation."""
from __future__ import annotations
import math
from bisect import bisect_left, bisect_right
from collections import namedtuple
from collections.abc import Mapping, Sequence
from datetime import date
from typing import Optional

Book = Mapping[float, Mapping[str, Optional[float]]]
Books = Mapping[date, Book]
Term = namedtuple('Term', 'growth strike forward total count')
TARGET = 30

def parity_forward(book: Book, strikes: Sequence[float], growth: float) -> tuple[float | None, float | None]:
    # min keeps the first (lowest) strike on a tie.
    pairs = ((k, book[k]['C'] - book[k]['P']) for k in strikes
             if book[k].get('C') is not None and book[k].get('P') is not None)
    strike, diff = min(pairs, key=lambda pair: abs(pair[1]), default=(None, None))
    if strike is None: return None, None
    fwd = strike + growth * diff
    return strike, fwd if 0 < fwd < math.inf else None

def strip_variance(book: Book, strikes: Sequence[float], fwd: float, growth: float, *,
                   strict_floor: bool) -> tuple[float | None, int]:
    """SSE requires K0 < F. Settlement indices also allow equality."""
    i = (bisect_left if strict_floor else bisect_right)(strikes, fwd)
    if not i: return None, 0
    k0 = strikes[i - 1]
    call, put = book[k0].get('C'), book[k0].get('P')
    if call is None or put is None: return None, 0
    def mark(k):
        return (call + put) / 2 if k == k0 else book[k].get('P' if k < k0 else 'C')
    points = [(k, q) for k in strikes if (q := mark(k)) is not None]
    if not points[0][0] < k0 < points[-1][0]: return None, len(points)
    # One-sided differences at the ends, centered differences inside.
    keys = [k for k, _ in points]
    widths = [keys[1] - keys[0], *((b - a) / 2 for a, b in zip(keys, keys[2:])), keys[-1] - keys[-2]]
    integral = math.fsum(w * q / (k * k) for w, (k, q) in zip(widths, points))
    total = 2 * growth * integral - (fwd / k0 - 1) ** 2
    return (total if 0 < total < math.inf else None), len(points)

def price_term(book, days, rate_pct, *, strict_floor):
    growth = 1 + rate_pct * days / 36000  # 1M Shibor in percent, simple ACT/360.
    strikes = sorted(book)
    strike, fwd = parity_forward(book, strikes, growth)
    if fwd is None: return Term(growth, strike, None, None, 0)
    return Term(growth, strike, fwd, *strip_variance(book, strikes, fwd, growth, strict_floor=strict_floor))

def fixed_bracket(day, maturities):
    """Stop at the first upper bound so HO need not fetch later exchange parameters."""
    lower = None
    for expiry, key in maturities:
        days = (expiry - day).days
        if 0 < days <= TARGET: lower = expiry, key
        if days >= TARGET: return lower, (expiry, key)
    return lower, None

def annual_pct(total: float, days: float) -> float:
    return round(100 * math.sqrt(365 * total / days), 5)

def fixed_30_pct(d1, v1, d2, v2):
    if v1 is None or v2 is None or not 0 < d1 <= TARGET <= d2: return None
    if d1 == d2: return annual_pct(v1, TARGET)
    weight = (d2 - TARGET) / (d2 - d1)
    return annual_pct(weight * v1 + (1 - weight) * v2, TARGET)
