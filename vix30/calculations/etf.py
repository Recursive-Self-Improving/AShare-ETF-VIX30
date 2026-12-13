"""SSE-style QVIX from closes or synchronized marks, and legacy VIX from settlements."""
import math
from collections.abc import Mapping
from datetime import date, datetime, time

from .variance import TARGET, Book, Books, fixed_30_pct, fixed_bracket, price_term

CLOSE = time(15)  # Asia/Shanghai local time on the exchange's last trading day.
ROLL_DAYS = 7


def estimate(asof: datetime, books: Books, rate_pct: float | None) -> dict:
    """Price the first two eligible listed months, including any unpriced month.

    Roll on the calendar date. Interpolation weights use the time left until 15:00.
    """
    day = asof.date()
    row = {'trade_date': day, 'shibor_1m_pct': rate_pct}
    if not books:
        return dict(row, status='missing_chain')
    if rate_pct is None:
        return dict(row, status='missing_rate')
    if not math.isfinite(rate_pct):
        raise ValueError(f'{day}: 无效 1M Shibor')
    eligible = sorted(e for e in books if (e - day).days > ROLL_DAYS)
    if not eligible:
        return dict(row, status='no_eligible_expiry')

    nodes = []
    for label, expiry in zip(('short', 'long'), eligible):
        days = (datetime.combine(expiry, CLOSE) - asof).total_seconds() / 86400
        term = price_term(books[expiry], days, rate_pct, strict_floor=True)
        row[label + '_expiry'] = expiry
        row[label + '_strikes'] = term.count
        nodes.append((days, term.total))
        if days >= TARGET:
            break

    d1, v1 = nodes[0]
    if d1 >= TARGET:  # SSE note 3: annualize this maturity alone, even beyond 30 days.
        variance = v1 / d1 if v1 is not None else None
        status = 'exact_30d' if d1 == TARGET else 'front_gt_30d'
    elif len(nodes) < 2 or nodes[1][0] < TARGET:
        return dict(row, status='no_bracket')
    else:
        d2, v2 = nodes[1]
        variance = None
        if d2 == TARGET and v2 is not None:
            variance = v2 / TARGET
        elif v1 is not None and v2 is not None:
            variance = ((d2 - TARGET) * v1 + (TARGET - d1) * v2) / ((d2 - d1) * TARGET)
        status = 'interpolated' if d2 != TARGET else 'exact_30d'
    if variance is None:
        return dict(row, status='insufficient_chain')
    return dict(row, qvix_estimate_pct=round(100 * math.sqrt(365 * variance), 5), status=status)


def settlement_vix30(day: date, books: Books, listed: Mapping[date, int], rate: float | None) -> float | None:
    """Legacy settlement convention: fixed 30 calendar days, K0 may equal F."""
    if rate is None or not books:
        return None
    expiries = sorted(books.keys() | listed.keys())
    lower, upper = fixed_bracket(day, ((e, books.get(e, {})) for e in expiries))
    if lower is None or upper is None:
        return None
    (short, near_book), (long, far_book) = lower, upper
    d1, d2 = (short - day).days, (long - day).days
    near = price_term(near_book, d1, rate, strict_floor=False)
    far = near if short == long else price_term(far_book, d2, rate, strict_floor=False)
    return fixed_30_pct(d1, near.total, d2, far.total)


def daily(etf: str, day: date, closes: Books, settlements: Books, listed: Mapping[date, int],
          rate: float | None, contracts: int) -> dict:
    """Price the two versions independently and reconcile coverage of the QVIX terms."""
    strips: dict[date, Book] = {expiry: {} for expiry in listed}
    strips.update(closes)
    row = estimate(datetime.combine(day, CLOSE), strips, rate)
    legacy = settlement_vix30(day, settlements, listed, rate)
    if legacy is not None:
        row['legacy_vix30_pct'] = legacy
    used = {row[key] for key in ('short_expiry', 'long_expiry') if key in row}
    if used and used <= listed.keys():
        gaps = [listed[e] - sum(q is not None for pair in strips[e].values() for q in pair.values())
                for e in used]
        if min(gaps) < 0:
            raise ValueError(f'{day}: 实际合约数超过挂牌数，请核对期权链与挂牌表')
        row['missing_in_used_terms'] = sum(gaps)
    return dict(row, etf=etf, standard_contracts=contracts)
