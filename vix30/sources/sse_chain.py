"""Reconcile SSE standard contract disclosures with the TDX security-ID history."""
import math
import re
import sys
from bisect import bisect_left, bisect_right
from collections.abc import Iterator
from datetime import date
from zipfile import ZipFile

from .sse import nominal_expiry
from .tdx import BAR, as_date, close_price, prices, stamp

MEMBER = re.compile(r'8#([0-9]{8})\.day')
# SECURITY_ID -> (option side, expiry month, adjustment marker, encoded strike)
Contracts = dict[str, tuple[str, str, str, str]]
Manifest = dict[int, set[str]]  # one maturity, by numeric disclosure date


def archive_calendar(archive: ZipFile) -> tuple[list[int], dict[str, str], set[int]]:
    days: set[int] = set()
    single_session = set()
    members = {}
    for name in archive.namelist():
        match = MEMBER.fullmatch(name)
        if not match or match[1] in members:
            raise ValueError(f'unexpected TDX member {name}')
        members[match[1]] = name
        data = archive.read(name)
        days.update(day for day, _, _ in prices(data))
        if len(data) == BAR.size:
            single_session.add(BAR.unpack(data)[0])
    if not days:
        raise ValueError('Empty Tongdaxin archive')
    return sorted(days), members, single_session


def standard_contracts(metadata: dict[date, Contracts], listings: dict[date, Contracts],
                       cutoffs: dict[str, int]) -> Contracts:
    standard: Contracts = {}
    adjusted = set()
    for snapshot in (*metadata.values(), *listings.values()):
        for code, fields in snapshot.items():
            if fields[2] == 'M':
                if standard.setdefault(code, fields) != fields:
                    raise ValueError(f'conflicting standard SSE contract terms: {code}')
            else:
                adjusted.add(code)
    if unknown := (standard.keys() & adjusted) - cutoffs.keys():
        raise ValueError(f'SSE contracts adjusted without a verified date: {sorted(unknown)}')
    return standard


def expiry_dates(calendar: list[int], months: set[str], lookup) -> dict[str, int]:
    """Shift the fourth Wednesday to the next session. Require explicit dates beyond the archive."""
    expiries = {}
    for month in months:
        index = bisect_left(calendar, stamp(nominal_expiry(month)))
        if index < len(calendar):
            expiries[month] = calendar[index]
    if pending := months - expiries.keys():
        try:
            expiries.update((month, stamp(expiry)) for month, expiry in lookup(pending).items() if month in pending)
        except (OSError, ValueError) as error:
            print(f'Skipping unavailable SSE maturities: {error}', file=sys.stderr)
    return expiries


def missing_sessions(code: str, dates: set[int], manifest: Manifest, requested: list[int],
                     expiry: int, cutoff: int) -> set[int]:
    """A first disclosure before the first bar implies a possibly missing opening segment."""
    first_seen = next((day for day, codes in manifest.items() if code in codes), expiry)
    opening = min(dates, default=expiry)
    if opening > first_seen:
        # The last disclosure without this contract bounds its possible listing date.
        preceding = max((d for d, codes in manifest.items() if d < first_seen and code not in codes), default=0)
        begin = bisect_right(requested, preceding)
    else:
        begin = bisect_left(requested, opening)
    stop = bisect_left(requested, min(expiry, cutoff))
    return set(requested[begin:stop]) - dates


class StripAudit:
    """Track completeness against dated risk disclosures and the live-month rule."""

    def __init__(self, metadata: dict[date, Contracts], requested: list[int]):
        self.requested = requested
        self.zeros = 0
        self.expected: dict[int, dict[str, set[str]]] = {}
        self.manifests: dict[str, Manifest] = {}
        for day, snapshot in sorted(metadata.items()):
            strips: dict[str, set[str]] = {}
            self.expected[stamp(day)] = strips
            for code, (_, month, marker, _) in snapshot.items():
                if marker == 'M':
                    strips.setdefault(month, set()).add(code)
            for month, codes in strips.items():
                self.manifests.setdefault(month, {})[stamp(day)] = codes
        self.observed: dict[int, dict[str, set[str]]] = {day: {} for day in self.expected}
        self.horizons = {month: max(manifest) for month, manifest in self.manifests.items()}
        self.active: dict[int, set[str]] = {}
        self.bad: set[int] = set()

    def _settlement(self, day: int, expiry: int, settle: float) -> str | None:
        if not math.isfinite(settle) or settle < 0:
            self.bad.add(day)
            return None
        price = f'{settle:.4f}'
        if price == '0.0000':
            self.zeros += 1
            if day != expiry:
                self.bad.add(day)
            return None
        return price

    def contract_bars(self, code: str, month: str, expiry: int, cutoff: int,
                      bars: list[tuple[int, float, float]]) -> Iterator[tuple[int, float, str]]:
        """Audit the full lifecycle, yielding only the requested standard segment."""
        dates = {day for day, _, _ in bars}
        if len(dates) != len(bars) or any(day > expiry for day in dates):
            raise ValueError(f'TDX lifecycle does not match SSE expiry/calendar: {code}, expiry {expiry}')
        manifest = self.manifests.get(month, {})
        self.bad.update(missing_sessions(code, dates, manifest, self.requested, expiry, cutoff))
        for day, close, settle in bars:
            if day >= cutoff:
                continue  # Security IDs survive the M-to-A adjustment.
            if day in self.observed and day < expiry:
                self.observed[day].setdefault(month, set()).add(code)
            if not self.requested[0] <= day <= self.requested[-1]:
                continue
            price = self._settlement(day, expiry, settle)
            if price is None:
                continue
            if day < expiry and day <= self.horizons.get(month, 0):
                self.active.setdefault(day, set()).add(month)
            yield day, close, price

    def accepted(self, expiries: set[int]) -> set[int]:
        mismatched = {d for d, expected in self.expected.items() if expected != self.observed[d]}
        # On expiry day only three live maturities remain. Expiry-only
        # listings may be in the output, but never count as a live maturity.
        return {day for day in self.requested if day not in self.bad and day not in mismatched
                and len(self.active.get(day, ())) == (3 if day in expiries else 4)}


def verified_chain(archive, members, requested, metadata, standard, cutoffs, expiries):
    audit = StripAudit(metadata, requested)
    rows = []
    for code, (cp, month, _, strike) in standard.items():
        if month not in expiries:
            continue
        expiry = expiries[month]
        cutoff = cutoffs.get(code, expiry + 1)
        member = members.get(code)
        bars = list(prices(archive.read(member))) if member else []
        for day, close, price in audit.contract_bars(code, month, expiry, cutoff, bars):
            rows.append((day, expiry, f'{int(strike) / 1000:.3f}', cp, price, code, close_price(close)))

    accepted = audit.accepted(set(expiries.values()))
    if skipped := set(requested) - accepted:
        print(f'Skipping {len(skipped)} SSE sessions without verified standard strips '
              f'({as_date(min(skipped))}..{as_date(max(skipped))})', file=sys.stderr)
    return sorted(row for row in rows if row[0] in accepted), audit.zeros, sorted(accepted)
