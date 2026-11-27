"""OptBBS QVIX reconstruction under the published SSE iVX conventions; no index data input."""
import math
from bisect import bisect_left, bisect_right
from datetime import datetime, time


CLOSE = time(15)  # China Standard Time, including on the last trading day of an ETF option.


def parity_forward(book, strikes, growth):
    """Use one matched call/put pair. Sorted strikes break equal differences at the lower strike."""
    star = min((k for k in strikes if book[k].get('C') is not None and book[k].get('P') is not None),
               key=lambda k: abs(book[k]['C'] - book[k]['P']), default=None)
    if star is None:
        return None, None
    fwd = star + growth * (book[star]['C'] - book[star]['P'])
    return star, fwd if 0 < fwd < math.inf else None


def strip_variance(book, strikes, fwd, growth, *, strict_floor):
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
            width = k - points[i-1][0]
        else:
            width = (points[i+1][0] - points[i-1][0]) / 2
        terms.append(width * q / (k * k))
    total = 2 * growth * math.fsum(terms) - (fwd / k0 - 1) ** 2
    return (total if 0 < total < math.inf else None), len(points)


def estimate(asof, books, rate_pct, *, variance_strip=strip_variance):
    """One ETF, one local Shanghai timestamp, real expiry dates and per-contract marks (yuan/unit).

    `books[expiry][strike]['C'|'P']` may be missing. Keep listed expiries even if no price is
    available: never jump over an unpriceable front month. An experimental variance_strip gets
    the forward from the original quotes; it cannot change parity, the rate, or tenor selection.
    """
    day = asof.date()
    row = {'trade_date': day, 'shibor_1m_pct': rate_pct}
    if not books:
        return dict(row, status='missing_chain')
    if rate_pct is None:
        return dict(row, status='missing_rate')
    if not math.isfinite(rate_pct):
        raise ValueError(f'{day}: 无效 1M Shibor')
    # Roll by calendar date, not number of remaining trading sessions. Intraday weights use time to 15:00.
    eligible = sorted(e for e in books if (e - day).days > 7)
    if not eligible:
        return dict(row, status='no_eligible_expiry')
    nodes = []
    for label, expiry in zip(('short', 'long'), eligible):
        days = (datetime.combine(expiry, CLOSE) - asof).total_seconds() / 86400
        growth = 1 + rate_pct * days / 36000  # Dated 1M Shibor, simple ACT/360, proxy for exp(R*T).
        book = books[expiry]
        strikes = sorted(book)
        _, fwd = parity_forward(book, strikes, growth)
        total, count = ((None, 0) if fwd is None else
                        variance_strip(book, strikes, fwd, growth, strict_floor=True))
        row[label + '_expiry'] = expiry
        row[label + '_strikes'] = count
        nodes.append((days, total))
        if days >= 30:
            break
    d1, v1 = nodes[0]
    if d1 >= 30:  # Note 3 in the SSE methodology, not a substitute for a missing tenor.
        variance = v1 / d1 if v1 is not None else None
        status = 'exact_30d' if d1 == 30 else 'front_gt_30d'
    elif len(nodes) < 2 or nodes[1][0] < 30:
        return dict(row, status='no_bracket')
    else:
        d2, v2 = nodes[1]
        variance = None
        if d2 == 30 and v2 is not None:
            variance = v2 / 30
        elif v1 is not None and v2 is not None:
            variance = ((d2 - 30) * v1 + (30 - d1) * v2) / ((d2 - d1) * 30)
        status = 'interpolated' if d2 != 30 else 'exact_30d'
    if variance is None:
        return dict(row, status='insufficient_chain')
    return dict(row, qvix_estimate_pct=round(100 * math.sqrt(365 * variance), 5), status=status)
