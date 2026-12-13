"""One maturity's variance swap and the fixed-30-day settlement convention."""
from __future__ import annotations

import math
from bisect import bisect_left, bisect_right
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import date
from typing import Optional, TypeVar

Book = Mapping[float, Mapping[str, Optional[float]]]
Books = Mapping[date, Book]
Key = TypeVar('Key')
TARGET = 30


def parity_forward(book: Book, strikes: Sequence[float], growth: float) -> tuple[float | None, float | None]:
    """Use one matched call/put pair. Sorted strikes break equal differences at the lower strike."""
    best = None
    for strike in strikes:
        call, put = book[strike].get('C'), book[strike].get('P')
        if call is None or put is None:
            continue
        difference = call - put
        if best is None or abs(difference) < abs(best[1]):
            best = strike, difference
    if best is None:
        return None, None
    star, difference = best
    fwd = star + growth * difference
    return star, fwd if 0 < fwd < math.inf else None


def strip_variance(book: Book, strikes: Sequence[float], fwd: float, growth: float, *,
                   strict_floor: bool) -> tuple[float | None, int]:
    """Total (not annualized) variance on observed strikes. SSE specifies K0 < F, not K0 <= F."""
    index = (bisect_left if strict_floor else bisect_right)(strikes, fwd) - 1
    if index < 0:
        return None, 0
    k0 = strikes[index]
    call, put = book[k0].get('C'), book[k0].get('P')
    if call is None or put is None:
        return None, 0
    points = []
    for k in strikes:
        q = (call + put) / 2 if k == k0 else book[k].get('P' if k < k0 else 'C')
        if q is not None:
            points.append((k, q))
    if not points[0][0] < k0 < points[-1][0]:
        return None, len(points)
    terms = []
    for i, (k, q) in enumerate(points):
        if i == 0:
            width = points[1][0] - k
        elif i == len(points) - 1:
            width = k - points[i - 1][0]
        else:
            width = (points[i + 1][0] - points[i - 1][0]) / 2
        terms.append(width * q / (k * k))
    total = 2 * growth * math.fsum(terms) - (fwd / k0 - 1) ** 2
    return (total if 0 < total < math.inf else None), len(points)


@dataclass(frozen=True)
class Term:
    """Funding growth factor, matched strike/forward and total strip variance."""
    growth: float
    strike: float | None
    forward: float | None
    total: float | None
    count: int


def price_term(book: Book, days: float, rate_pct: float, *, strict_floor: bool) -> Term:
    growth = 1 + rate_pct * days / 36000  # 1M Shibor in percent, simple ACT/360.
    strikes = sorted(book)
    strike, forward = parity_forward(book, strikes, growth)
    if forward is None:
        return Term(growth, strike, None, None, 0)
    total, count = strip_variance(book, strikes, forward, growth, strict_floor=strict_floor)
    return Term(growth, strike, forward, total, count)


def fixed_bracket(day: date, maturities: Iterable[tuple[date, Key]]) -> tuple[
        tuple[date, Key] | None, tuple[date, Key] | None]:
    """Consume ordered, dated maturities only up to the first upper bound.

    Include listed but unpriced months. An exact match occupies both sides.
    HO supplies a lazy iterator so no later exchange parameters are requested.
    """
    lower = None
    for expiry, key in maturities:
        days = (expiry - day).days
        if days <= 0:
            continue
        if days <= TARGET:
            lower = (expiry, key)
        if days >= TARGET:
            return lower, (expiry, key)
    return lower, None


def annual_pct(total: float, days: float) -> float:
    return round(100 * math.sqrt(365 * total / days), 5)


def fixed_30_pct(d1: int, v1: float | None, d2: int, v2: float | None) -> float | None:
    """Annualize interpolated total variance. No extrapolation or nearest-term fill."""
    if v1 is None or v2 is None or not 0 < d1 <= TARGET <= d2:
        return None
    if d1 == d2:
        return annual_pct(v1, TARGET)
    weight = (d2 - TARGET) / (d2 - d1)
    return annual_pct(weight * v1 + (1 - weight) * v2, TARGET)
