"""Reconcile SSE standard contract disclosures with the TDX security-ID history."""
import math, re, sys
from bisect import bisect_left, bisect_right
from collections import defaultdict
from zipfile import ZipFile
from .sse import expiry_sessions
from .tdx import BAR, as_date, close_price, prices, stamp

MEMBER = re.compile(r'8#([0-9]{8})\.day')

def archive_calendar(archive: ZipFile) -> tuple[list[int], dict[str, str], set[int]]:
    days, members, single = set(), {}, set()
    for name in archive.namelist():
        match = MEMBER.fullmatch(name)
        if not match or match[1] in members: raise ValueError(f'unexpected TDX member {name}')
        members[match[1]] = name
        data = archive.read(name)
        days.update(day for day, _, _ in prices(data))
        if len(data) == BAR.size: single.add(BAR.unpack(data)[0])
    if not days: raise ValueError('Empty Tongdaxin archive')
    return sorted(days), members, single

def standard_contracts(metadata, listings, cutoffs):
    standard, adjusted = {}, set()
    for snapshot in (*metadata.values(), *listings.values()):
        for code, fields in snapshot.items():
            if fields[2] != 'M':
                adjusted.add(code)
            elif standard.setdefault(code, fields) != fields:
                raise ValueError(f'conflicting standard SSE contract terms: {code}')
    if unknown := (standard.keys() & adjusted) - cutoffs.keys():
        raise ValueError(f'SSE contracts adjusted without a verified date: {sorted(unknown)}')
    return standard

def expiry_dates(calendar, months, lookup):
    expiries = expiry_sessions(calendar, months)
    if pending := months - expiries.keys():
        try:
            expiries.update((m, stamp(d)) for m, d in lookup(pending).items() if m in pending)
        except (OSError, ValueError) as error:
            print(f'Skipping unavailable SSE maturities: {error}', file=sys.stderr)
    return expiries

def missing_sessions(code, dates, manifest, requested, expiry, cutoff):
    """Bound a missing opening segment by the last disclosure without this contract."""
    first_seen = next((d for d, codes in manifest.items() if code in codes), expiry)
    opening = min(dates, default=expiry)
    if opening > first_seen:
        preceding = max((d for d, ids in manifest.items() if d < first_seen and code not in ids), default=0)
        begin = bisect_right(requested, preceding)
    else:
        begin = bisect_left(requested, opening)
    return set(requested[begin:bisect_left(requested, min(expiry, cutoff))]) - dates

def verified_chain(archive, members, requested, metadata, standard, cutoffs, expiries):
    # A standard ID has a unique maturity. Check the ID set per day and the last disclosure per month.
    expected, manifests = {}, defaultdict(dict)
    for day, snapshot in sorted(metadata.items()):
        d = stamp(day)
        expected[d] = {code for code, fields in snapshot.items() if fields[2] == 'M'}
        for code in expected[d]:
            month = snapshot[code][1]
            manifests[month].setdefault(d, set()).add(code)
    observed, active = defaultdict(set), defaultdict(set)
    bad, rows, zeros = set(), [], 0
    for code, (cp, month, _, strike) in standard.items():
        if month not in expiries: continue
        expiry, manifest = expiries[month], manifests[month]
        cutoff = cutoffs.get(code, expiry + 1)
        bars = list(prices(archive.read(members[code]))) if members.get(code) else []
        dates = {d for d, _, _ in bars}
        if len(dates) != len(bars) or max(dates, default=expiry) > expiry:
            raise ValueError(f'TDX lifecycle does not match SSE expiry/calendar: {code}, expiry {expiry}')
        bad.update(missing_sessions(code, dates, manifest, requested, expiry, cutoff))
        horizon = max(manifest, default=0)
        for day, close, settle in bars:
            # The security ID survives adjustment, but only earlier bars have the original terms.
            if day >= cutoff or not requested[0] <= day <= requested[-1]: continue
            if day < expiry and day in expected: observed[day].add(code)
            if not 0 <= settle < math.inf:
                bad.add(day)
                continue
            price = f'{settle:.4f}'
            if price == '0.0000':
                zeros += 1
                if day != expiry: bad.add(day)
                continue
            if day < expiry and day <= horizon: active[day].add(month)
            rows.append((day, expiry, f'{int(strike) / 1000:.3f}', cp, price, code, close_price(close)))
    bad.update(d for d in expected if expected[d] != observed[d])
    # On expiry day only three live maturities remain.
    expiry_days = set(expiries.values())
    accepted = {d for d in requested if d not in bad and len(active[d]) == (3 if d in expiry_days else 4)}
    if skipped := set(requested) - accepted:
        print(f'Skipping {len(skipped)} SSE sessions without verified standard strips '
              f'({as_date(min(skipped))}..{as_date(max(skipped))})', file=sys.stderr)
    return sorted(row for row in rows if row[0] in accepted), zeros, sorted(accepted)
