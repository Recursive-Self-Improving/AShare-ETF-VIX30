"""ETF closes and settlements have independent prices, maturity selection and K0 rules."""
import math
from collections.abc import Mapping
from datetime import date, datetime, time
from .variance import TARGET, Books, fixed_30_pct, fixed_bracket, price_term

CLOSE, ROLL_DAYS = time(15), 7

def estimate(asof: datetime, books: Books, rate_pct: float | None) -> dict:
    day = asof.date()
    row = dict(trade_date=day, shibor_1m_pct=rate_pct)
    if not books: return dict(row, status='missing_chain')
    if rate_pct is None: return dict(row, status='missing_rate')
    if not math.isfinite(rate_pct): raise ValueError(f'{day}: 无效 1M Shibor')
    # Roll by calendar date, but interpolate on the actual time to 15:00.
    eligible = sorted(e for e in books if (e - day).days > ROLL_DAYS)
    if not eligible: return dict(row, status='no_eligible_expiry')
    nodes = []
    for side, expiry in zip(('short', 'long'), eligible):
        days = (datetime.combine(expiry, CLOSE) - asof).total_seconds() / 86400
        term = price_term(books[expiry], days, rate_pct, strict_floor=True)
        row[side + '_expiry'], row[side + '_strikes'] = expiry, term.count
        nodes.append((days, term.total))
        if days >= TARGET: break
    (d1, v1), (d2, v2) = nodes[0], nodes[-1]
    if d2 < TARGET: return dict(row, status='no_bracket')
    if v2 is None or (d1 < TARGET < d2 and v1 is None): return dict(row, status='insufficient_chain')
    if d1 < TARGET < d2:
        variance = ((d2 - TARGET) * v1 + (TARGET - d1) * v2) / ((d2 - d1) * TARGET)
        status = 'interpolated'
    else:  # Exact target on either side, or SSE note 3's longer front maturity.
        variance = v2 / d2
        status = 'exact_30d' if d2 == TARGET else 'front_gt_30d'
    return dict(row, qvix_estimate_pct=round(100 * math.sqrt(365 * variance), 5), status=status)

def settlement_vix30(day: date, books: Books, listed: Mapping[date, int], rate: float | None) -> float | None:
    if rate is None or not books: return None
    expiries = sorted(books.keys() | listed.keys())
    lower, upper = fixed_bracket(day, ((e, books.get(e, {})) for e in expiries))
    if lower is None or upper is None: return None
    (start, near), (end, far) = lower, upper
    d1, d2 = (start - day).days, (end - day).days
    v1 = price_term(near, d1, rate, strict_floor=False).total
    v2 = v1 if d1 == d2 else price_term(far, d2, rate, strict_floor=False).total
    return fixed_30_pct(d1, v1, d2, v2)

def daily(etf, day, closes, settlements, listed, rate, contracts):
    # Include unpriced listed months, even if a later strip is complete.
    strips = {e: {} for e in listed} | closes
    row = estimate(datetime.combine(day, CLOSE), strips, rate)
    if (legacy := settlement_vix30(day, settlements, listed, rate)) is not None:
        row['legacy_vix30_pct'] = legacy
    used = {row[k] for k in ('short_expiry', 'long_expiry') if k in row}
    if used and used <= listed.keys():
        gaps = [listed[e] - sum(q is not None for pair in strips[e].values() for q in pair.values()) for e in used]
        if min(gaps) < 0: raise ValueError(f'{day}: 实际合约数超过挂牌数，请核对期权链与挂牌表')
        row['missing_in_used_terms'] = sum(gaps)
    return dict(row, etf=etf, standard_contracts=contracts)
