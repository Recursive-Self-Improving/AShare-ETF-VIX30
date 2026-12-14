"""HO strip variance and near-ATM Black implied variance from settlements."""
from __future__ import annotations
from math import erfc, log, sqrt
from ..markets import HO_FIXED, HO_NEAREST
from .variance import TARGET, Book, annual_pct, fixed_30_pct, price_term

def atm_total_variance(fwd: float, strike: float, undiscounted_otm: float) -> float | None:
    """Invert the cheaper option in total standard deviation. sign is +1 for calls."""
    if not 0 < undiscounted_otm < min(fwd, strike): return None
    sign = 1 if strike >= fwd else -1
    log_fk, lo, hi = log(fwd / strike), 0.0, 16.0
    for _ in range(56):
        s = (lo + hi) / 2
        d1 = log_fk / s + s / 2
        d2 = d1 - s
        price = sign * (fwd * erfc(-sign * d1 / sqrt(2)) - strike * erfc(-sign * d2 / sqrt(2))) / 2
        lo, hi = (s, hi) if price < undiscounted_otm else (lo, s)
    return ((lo + hi) / 2) ** 2

def term(book: Book, days: int, rate_pct: float) -> tuple[float | None, float | None, int]:
    priced = price_term(book, days, rate_pct, strict_floor=False)
    star, fwd = priced.strike, priced.forward
    if fwd is None: return None, None, 0
    otm = book[star]['C' if star >= fwd else 'P']
    return priced.total, atm_total_variance(fwd, star, priced.growth * otm), priced.count

def daily(day, books, lower, upper, rate):
    row = dict(trade_date=day, shibor_1m_pct=rate)
    if not books or rate is None:
        return dict(row, status='no_ho' if not books else 'missing_rate')
    values = {}
    for side, node in [('short', lower), ('long', upper)]:
        if node is None: continue
        expiry, month = node
        days = (expiry - day).days
        if days not in values:
            values[days] = term(books[month], days, rate)
        row[side + '_expiry'], row[side + '_strikes'] = expiry, values[days][2]
    if values:
        nearest = min(values, key=lambda d: (abs(d - TARGET), d))
        row['nearest_dte'] = nearest
        row.update((k, annual_pct(v, nearest)) for k, v in zip(HO_NEAREST, values[nearest]) if v is not None)
    if lower is None or upper is None: return dict(row, status='no_bracket')
    d1, d2 = min(values), max(values)
    for name, a, b in zip(HO_FIXED, values[d1], values[d2]):
        if (reading := fixed_30_pct(d1, a, d2, b)) is not None:
            row[name] = reading
    status = 'exact_30d' if d1 == d2 else 'interpolated'
    return dict(row, status=status if 'vix30_pct' in row else 'insufficient_chain')
