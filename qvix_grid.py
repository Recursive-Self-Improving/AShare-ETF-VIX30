"""Research strips for the controlled QVIX study. Never used by the daily updater."""
import math
from itertools import pairwise

from qvix import parity_forward, strip_variance


def cent_grid(book, strikes):
    """SUFE-style interior price interpolation. Listed strikes are in thousandths of yuan."""
    result = book.copy()
    for lo, hi in pairwise(strikes):
        a, b = round(1000 * lo), round(1000 * hi)
        for cp in ('C', 'P'):
            lq, hq = book[lo].get(cp), book[hi].get(cp)
            if lq is None or hq is None:
                continue  # Do not interpolate across a missing leg, or extrapolate.
            for tick in range(a + 10, b, 10):
                result.setdefault(tick / 1000, {})[cp] = lq + (hq - lq) * (tick - a) / (b - a)
    return result


def wing_widths(book, strikes, fwd, growth):
    """Usable outer put/call strike and its log-distance in approximate ATM expected moves."""
    star, _ = parity_forward(book, strikes, growth)
    lo = next((k for k in strikes if k < fwd and book[k].get('P') is not None), None)
    hi = next((k for k in reversed(strikes) if k > fwd and book[k].get('C') is not None), None)
    if star is None or lo is None or hi is None:
        return ()
    move = math.sqrt(math.pi / 2) * growth * (book[star]['C'] + book[star]['P']) / fwd
    return ((lo, math.log(fwd / lo) / move), (hi, math.log(hi / fwd) / move))


def black_otm(fwd, k, std, side):
    """Undiscounted Black price, side=+1 call, -1 put; std = sigma*sqrt(T)."""
    d2 = math.log(fwd / k) / std - std / 2
    z = -side / math.sqrt(2)
    return side / 2 * (fwd * math.erfc(z * (d2 + std)) - k * math.erfc(z * d2))


def edge_std(fwd, k, price, side):
    if not 0 < price < (fwd if side == 1 else k):
        return None  # No finite OTM implied volatility; do not substitute an ATM volatility.
    lo, hi = 0., 1.
    while black_otm(fwd, k, hi, side) < price:
        hi *= 2
    for _ in range(48):
        mid = (lo + hi) / 2
        if black_otm(fwd, k, mid, side) < price:
            lo = mid
        else:
            hi = mid
    return (lo + hi) / 2


def study_strip(book, strikes, fwd, growth, *, strict_floor, grid=False, wings=False):
    native = strip_variance(book, strikes, fwd, growth, strict_floor=strict_floor)
    if native[0] is None:
        return native  # Synthetic strikes may not rescue a missing native strip.
    expanded = cent_grid(book, strikes) if grid else book
    if wings:
        # Research candidate only: on a narrow side hold its actual edge IV flat. Add 24
        # log-spaced OTM quotes to four boundary standard deviations; never alter interior quotes.
        sides = wing_widths(book, strikes, fwd, growth)
        if not sides:
            return None, native[1]  # No evidence for one of the two edges.
        for side, (k, width) in zip((-1, 1), sides):
            if width >= 1:
                continue
            cp = 'C' if side == 1 else 'P'
            std = edge_std(fwd, k, growth * book[k][cp], side)
            if std is None:
                return None, native[1]
            span = side * 4 * std - math.log(k / fwd)
            if side * span <= 0:
                continue
            if expanded is book:
                expanded = book.copy()
            for i in range(1, 25):
                strike = k * math.exp(span * i / 24)
                # An outer listed strike may have only the ITM leg; retain that leg if coincident.
                expanded[strike] = {**expanded.get(strike, {}), cp: black_otm(fwd, strike, std, side) / growth}
    if expanded is book:
        return native
    return strip_variance(expanded, sorted(expanded), fwd, growth, strict_floor=strict_floor)
