"""HO settlement-based strip variance and near-ATM Black implied variance."""
from __future__ import annotations

import math
from collections.abc import Mapping
from datetime import date

from ..markets import HO_FIXED, HO_NEAREST
from .variance import TARGET, Book, annual_pct, fixed_30_pct, price_term

Maturity = tuple[date, str]


def atm_total_variance(fwd: float, strike: float, undiscounted_otm: float) -> float | None:
    # Invert in total standard deviation, so the result is sigma^2 * T.
    call = strike >= fwd
    if not 0 < undiscounted_otm < (fwd if call else strike):
        return None
    log_fk = math.log(fwd / strike)
    lo, hi = 0.0, 16.0
    for _ in range(56):
        s = (lo + hi) / 2
        d1 = log_fk / s + s / 2
        d2 = d1 - s
        if call:
            price = (fwd * math.erfc(-d1 / math.sqrt(2)) - strike * math.erfc(-d2 / math.sqrt(2))) / 2
        else:
            price = (strike * math.erfc(d2 / math.sqrt(2)) - fwd * math.erfc(d1 / math.sqrt(2))) / 2
        if price < undiscounted_otm:
            lo = s
        else:
            hi = s
    return ((lo + hi) / 2) ** 2


def term(book: Book, days: int, rate_pct: float) -> tuple[float | None, float | None, int]:
    """The ATM estimate does not depend on having both wings of the strip."""
    priced = price_term(book, days, rate_pct, strict_floor=False)
    star, fwd = priced.strike, priced.forward
    if star is None or fwd is None:
        return None, None, 0
    otm = book[star]['C' if star >= fwd else 'P']
    assert otm is not None  # The parity strike has two prices.
    atm = atm_total_variance(fwd, star, priced.growth * otm)
    return priced.total, atm, priced.count


def daily(day: date, books: Mapping[str, Book], lower: Maturity | None,
          upper: Maturity | None, rate: float | None) -> dict:
    """Calculate HO diagnostics from exchange-dated maturities already selected for the day."""
    row = {'trade_date': day, 'shibor_1m_pct': rate}
    if not books or rate is None:
        return dict(row, status='no_ho' if not books else 'missing_rate')
    values = {}
    for side, node in [('short', lower), ('long', upper)]:
        if node is None:
            continue
        expiry, month = node
        days = (expiry - day).days
        if days not in values:
            values[days] = term(books[month], days, rate)
        row[side + '_expiry'] = expiry
        row[side + '_strikes'] = values[days][2]

    if values:
        days = min(values, key=lambda d: (abs(d - TARGET), d))
        row['nearest_dte'] = days
        for i, name in enumerate(HO_NEAREST):
            total = values[days][i]
            if total is not None:
                row[name] = annual_pct(total, days)
    if lower is None or upper is None:
        return dict(row, status='no_bracket')
    d1, d2 = min(values), max(values)
    for i, name in enumerate(HO_FIXED):
        reading = fixed_30_pct(d1, values[d1][i], d2, values[d2][i])
        if reading is not None:
            row[name] = reading
    if 'vix30_pct' not in row:
        return dict(row, status='insufficient_chain')
    return dict(row, status='exact_30d' if d1 == d2 else 'interpolated')
