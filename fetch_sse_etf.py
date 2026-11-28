#!/usr/bin/env python3
"""Download standard SSE 510050 or 588000 option settlements and closes. Python 3.10+, stdlib only.

Only trading codes with marker M are eligible; zero expiry-day settlements are
excluded. For 510050, dated SSE snapshots bound the standard terms of contracts
adjusted on ETF ex-dividend dates.
Prices: https://www.tdx.com.cn/article/alldata.html (上海股票期权日线).
The option .day record is <IffffIIf; the last float is same-day settlement,
not the preceding close float. Layout: https://www.daotoyi.cn/pages/2cdc20/.
Metadata: https://www.sse.com.cn/assortment/options/risk/ (historical contract
IDs), https://www.sse.com.cn/assortment/options/disclo/info/ (same-day listings)
and https://www.sse.com.cn/disclosure/optioninfo/preinfo/ (live expiry dates).
Exchange specs: https://www.sse.com.cn/lawandrules/sselawsrules2025/option/c/c_20250611_10781536.shtml
and https://www.sse.com.cn/lawandrules/sselawsrules2025/option/c/c_20250611_10781552.shtml.
"""

import argparse
import bisect
import csv
import gzip
import io
import json
import math
import os
import re
import shutil
import struct
import sys
import tempfile
import time
import zipfile
from concurrent.futures import ThreadPoolExecutor
from datetime import date, timedelta
from pathlib import Path
from urllib.parse import urlencode
from urllib.request import Request, urlopen

ARCHIVE = 'https://www.tdx.com.cn/products/data/data/vipdoc/shqqday.zip'
SSE_QUERY = 'https://query.sse.com.cn/commonQuery.do?'
RISK = 'SSE_ZQPZ_YSP_GGQQZSXT_YSHQ_QQFXZB_DATE_L'
PREINFO = 'SSE_ZQPZ_YSP_GGQQZSXT_XXPL_DRHY_SEARCH_L'
LISTED = 'SSE_ZQPZ_YSP_OPTZSXT_ADJUST_INFO_HYXG_SEARCH_L'
CACHE = Path(os.environ.get('XDG_CACHE_HOME', Path.home() / '.cache')) / 'fetch_star50'
LISTING_DATES = {'510050': date(2015, 2, 9), '588000': date(2023, 6, 5)}
RISK_SYMBOLS = {'510050': '50ETF', '588000': '科创50'}
ACTIONS_URL = 'https://fundf10.eastmoney.com/fhsp_510050.html'
RECORD = struct.Struct('<IffffIIf')
MEMBER = re.compile(r'8#([0-9]{8})\.day')
SYMBOL = re.compile(r'(510050|588000)([CP])([0-9]{4})([A-Z])([0-9]{5})')
HEADER = ('trade_date', 'expiry', 'strike', 'cp', 'settle', 'contract_code', 'close')


def as_date(yyyymmdd):
    return date.fromisoformat(str(yyyymmdd)[:4] + '-' + str(yyyymmdd)[4:6] + '-' + str(yyyymmdd)[6:])


def ymd(day):
    return day.year * 10000 + day.month * 100 + day.day


def nominal_expiry(month):
    first = date(2000 + int(month[:2]), int(month[2:]), 1)
    return first + timedelta(days=(2 - first.weekday()) % 7 + 21)


def sse(sql_id, **parameters):
    url = SSE_QUERY + urlencode(dict(isPagination='false', sqlId=sql_id, **parameters))
    req = Request(url, headers={'Referer': 'https://www.sse.com.cn/', 'User-Agent': 'Mozilla/5.0'})
    for attempt in range(3):
        try:
            with urlopen(req, timeout=20) as response:
                payload = response.read()
            break
        except OSError as error:
            if attempt == 2:
                raise ValueError(f'SSE {sql_id} {parameters}: {error}') from error
            time.sleep(attempt + 1)
    result = json.loads(payload)
    if result['actionErrors'] or result['fieldErrors']:
        raise ValueError(f'SSE rejected {sql_id}: {result["actionErrors"]} {result["fieldErrors"]}')
    return payload, result['result']


def market_cache(etf):
    return CACHE if etf == '588000' else CACHE / etf


def contract_fields(etf, row):
    code = row['SECURITY_ID']
    symbol = row['CONTRACT_ID']
    match = SYMBOL.fullmatch(symbol)
    if not re.fullmatch(r'[0-9]{8}', code) or not match or match[1] != etf:
        raise ValueError(f'unexpected {etf} contract: {code} {symbol}')
    return code, match.groups()[1:]


def risk_snapshot(etf, day):
    path = market_cache(etf) / 'risk' / f'{day:%Y%m%d}.json'
    if path.is_file():
        rows = json.loads(path.read_bytes())['result']
    else:
        payload, rows = sse(RISK, trade_date=day.strftime('%Y%m%d'), contractSymbol=RISK_SYMBOLS[etf])
    if not rows or any(row['TRADE_DATE'] != day.isoformat() for row in rows):
        raise ValueError(f'empty or misdated SSE risk snapshot for {day}')
    contracts = dict(contract_fields(etf, row) for row in rows)
    if len(contracts) != len(rows):
        raise ValueError(f'duplicate SSE contract IDs on {day}')
    if not path.is_file():
        path.write_bytes(payload)
    return contracts


def expiry_day_listings(etf, day):
    date_code = day.strftime('%Y%m%d')
    path = market_cache(etf) / 'listing' / f'{date_code}-HYXG.json'
    if path.is_file():
        rows = json.loads(path.read_bytes())['result']
    else:
        payload, rows = sse(LISTED, adjustDate=date_code, securityCode=etf)
    contracts = {}
    for row in rows:
        code, fields = contract_fields(etf, row)
        if row['ADJUST_DATE'] != date_code or row['START_DATE'] != date_code:
            raise ValueError(f'misdated SSE listing {code} for {day}')
        if row['EXPIRE_DATE'] == date_code:
            if fields[2] == 'M' and row['CONTRACT_UNIT'] != '10000':
                raise ValueError(f'nonstandard SSE M contract: {code}')
            contracts[code] = fields
    if not path.is_file():
        path.write_bytes(payload)
    return contracts


def future_expiries(etf, months):
    path = market_cache(etf) / 'preinfo.json'
    for cached in ([True, False] if path.is_file() else [False]):
        if cached:
            rows = json.loads(path.read_bytes())['result']
        else:
            payload, rows = sse(PREINFO, securityId=etf)
        expiries = {}
        for row in rows:
            _, (_, month, marker, _) = contract_fields(etf, row)
            if marker != 'M':
                continue
            if row['CONTRACT_UNIT'] != '10000' or row['CHANGEFLAG'] != '否':
                raise ValueError(f'nonstandard SSE M contract: {row["CONTRACT_ID"]}')
            expiry = as_date(row['EXPIRE_DATE'])
            if month in expiries and expiries[month] != expiry:
                raise ValueError(f'conflicting SSE expiry dates for {month}')
            expiries[month] = expiry
        if months <= expiries.keys():
            if not cached:
                path.write_bytes(payload)
            return expiries
    raise ValueError(f'no explicit SSE expiry date for {sorted(months - expiries.keys())}')


def download(path):
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as temporary:
        tmp = Path(temporary.name)
    try:
        with urlopen(ARCHIVE, timeout=30) as response, tmp.open('wb') as output:
            shutil.copyfileobj(response, output)
        with zipfile.ZipFile(tmp):
            pass
        tmp.replace(path)
    finally:
        tmp.unlink(missing_ok=True)


def archive_calendar(archive):
    days = set()
    single_session = set()
    members = {}
    for name in archive.namelist():
        match = MEMBER.fullmatch(name)
        if not match or match[1] in members:
            raise ValueError(f'unexpected TDX member {name}')
        members[match[1]] = name
        data = archive.read(name)
        days.update(row[0] for row in RECORD.iter_unpack(data))
        if len(data) == RECORD.size:
            single_session.add(RECORD.unpack(data)[0])
    return sorted(days), members, single_session


def action_days(first, last):
    req = Request(ACTIONS_URL, headers={'User-Agent': 'Mozilla/5.0'})
    with urlopen(req, timeout=20) as response:
        html = response.read().decode('utf-8')
    dates = set()
    for table, column in (('cfxq', 2), ('fhxq', 1)):
        body = re.search(rf'<table[^>]*\b{table}\b[^>]*>.*?<tbody>(.*?)</tbody>', html, re.S)
        if not body:
            raise ValueError(f'missing 510050 corporate action table: {table}')
        rows = re.findall(r'<tr>(.*?)</tr>', body[1], re.S)
        if not rows:
            raise ValueError(f'empty 510050 corporate action table: {table}')
        for row in rows:
            cells = re.findall(r'<td>(.*?)</td>', row, re.S)
            if len(cells) <= column:
                raise ValueError(f'malformed 510050 corporate action row: {row}')
            dates.add(ymd(date.fromisoformat(cells[column])))
    return sorted(d for d in dates if first <= d <= last)


def adjustment_cutoffs(metadata, actions):
    cutoffs = {}
    for before, after in actions:
        previous = metadata[before]
        current = metadata[after]
        for code, fields in previous.items():
            if fields[2] != 'M':
                continue
            if code in current and current[code][2] == 'M':
                raise ValueError(f'510050 contract {code} was not adjusted on {after}')
            cutoffs[code] = ymd(after)
    return cutoffs


def snapshots(etf, calendar, single_session, start, end):
    requested = calendar[bisect.bisect_left(calendar, ymd(start)):bisect.bisect_right(calendar, ymd(end))]
    if not requested:
        return [], {}, {}, {}
    selected = {requested[0], requested[-1]}
    listing_days = set()
    fallback_days = {requested[-1]}
    for month in {str(day)[2:6] for day in requested}:
        index = bisect.bisect_left(calendar, ymd(nominal_expiry(month)))
        if index < len(calendar) and requested[0] <= calendar[index] <= requested[-1]:
            # Expiring options are absent from the risk release on expiry itself.
            selected.add(calendar[index - 1])
            fallback_days.add(calendar[index - 1])
            # A strike can be added on expiry itself (波动加挂), so neither
            # the expiry-eve nor expiry-day risk release contains it.
            if calendar[index] in single_session:
                listing_days.add(calendar[index])
    actions = []
    if etf == '510050':
        for day in action_days(requested[0], requested[-1]):
            index = bisect.bisect_left(calendar, day)
            if not index or calendar[index] != day:
                raise ValueError(f'510050 corporate action outside SSE trading calendar: {day}')
            actions.append((as_date(calendar[index - 1]), as_date(day)))
            selected.update((calendar[index - 1], day))
    selected = sorted(map(as_date, selected))
    listing_days = sorted(map(as_date, listing_days))
    def optional(fetch, day):
        try:
            return fetch(etf, day)
        except (OSError, ValueError) as error:
            print(f'Skipping unavailable SSE metadata for {day}: {error}', file=sys.stderr)
            return None

    def available(pool, fetch, days):
        return {day: data for day, data in zip(days, pool.map(lambda day: optional(fetch, day), days))
                if data is not None}

    with ThreadPoolExecutor(max_workers=3) as pool:
        metadata = available(pool, risk_snapshot, selected)
        fallback = sorted({as_date(calendar[bisect.bisect_left(calendar, day) - 1])
                           for day in fallback_days if as_date(day) not in metadata
                           and calendar[bisect.bisect_left(calendar, day) - 1] >= requested[0]}
                          - set(selected))
        metadata.update(available(pool, risk_snapshot, fallback))
        listings = available(pool, expiry_day_listings, listing_days)
    cutoffs = adjustment_cutoffs(metadata, actions)
    return requested, metadata, listings, cutoffs


def chain(etf, archive, calendar, members, requested, metadata, listings, cutoffs):
    standard = {}
    adjusted = set()
    checks = {}
    for day, snapshot in sorted(metadata.items()):
        day_code = ymd(day)
        strips = {}
        for code, fields in snapshot.items():
            if fields[2] == 'M':
                strips.setdefault(fields[1], set()).add(code)
        for month, codes in strips.items():
            checks.setdefault(month, {})[day_code] = codes
    for snapshot in (*metadata.values(), *listings.values()):
        for code, fields in snapshot.items():
            if fields[2] == 'M':
                if standard.setdefault(code, fields) != fields:
                    raise ValueError(f'conflicting standard SSE contract terms: {code}')
            else:
                adjusted.add(code)
    if unknown := (standard.keys() & adjusted) - cutoffs.keys():
        raise ValueError(f'SSE contracts adjusted without a verified date: {sorted(unknown)}')
    expiries = {}
    months = {fields[1] for fields in standard.values()}
    for month in months:
        index = bisect.bisect_left(calendar, ymd(nominal_expiry(month)))
        if index < len(calendar):
            expiries[month] = calendar[index]
    if pending := months - expiries.keys():
        try:
            expiries.update((month, ymd(expiry))
                            for month, expiry in future_expiries(etf, pending).items() if month in pending)
        except (OSError, ValueError) as error:
            print(f'Skipping unavailable SSE maturities: {error}', file=sys.stderr)

    first, last = requested[0], requested[-1]
    wanted = set(requested)
    bar_days = set()
    bad = set()
    rows = []
    zeros = 0
    active = {}
    observed = {ymd(day): {} for day in metadata}
    horizons = {month: max(manifest) for month, manifest in checks.items()}
    for code in standard.keys() | adjusted:
        member = members.get(code)
        bars = RECORD.iter_unpack(archive.read(member)) if member else ()
        fields = standard.get(code)
        if fields is None or fields[1] not in expiries:
            # An adjusted contract or an unresolved expiry still identifies its ETF's session.
            bar_days.update(r[0] for r in bars if r[0] in wanted)
            continue
        cp, month, _, strike = fields
        expiry = expiries[month]
        cutoff = cutoffs.get(code, expiry + 1)
        # The last disclosure without this listed contract bounds a potentially
        # missing opening segment; expiry-only listings do not affect live strips.
        manifest = checks.get(month, {})
        first_seen = next((day for day, codes in manifest.items() if code in codes), expiry)
        preceding = max((day for day, codes in manifest.items()
                         if day < first_seen and code not in codes), default=0)
        prices = [(r[0], r[4], r[7]) for r in bars]
        dates = {day for day, _, _ in prices}
        bar_days.update(wanted.intersection(dates))  # Includes this ID's post-adjustment bars, never their prices.
        if len(dates) != len(prices) or any(day > expiry for day in dates):
            raise ValueError(f'TDX lifecycle does not match SSE expiry/calendar: {code}, expiry {expiry}')
        # Records can precede the first sampled disclosure. If the first
        # disclosure predates that first bar, its listing date is not known.
        opening = min(dates, default=expiry)
        begin = (bisect.bisect_right(requested, preceding) if opening > first_seen else
                 bisect.bisect_left(requested, opening))
        stop = bisect.bisect_left(requested, min(expiry, cutoff))
        bad.update(day for day in requested[begin:stop] if day not in dates)
        for day, close, settle in prices:
            if day >= cutoff:
                continue  # The archive is keyed by security ID, which survives adjustment.
            if day in observed and day < expiry:
                observed[day].setdefault(month, set()).add(code)
            if not first <= day <= last:
                continue
            if not math.isfinite(settle) or settle < 0:
                bad.add(day)
                continue
            price = f'{settle:.4f}'
            if price == '0.0000':
                if day != expiry:
                    bad.add(day)
                zeros += 1
                continue
            if day < expiry and day <= horizons.get(month, 0):
                active.setdefault(day, set()).add(month)
            close_price = f'{close:.4f}' if math.isfinite(close) and close > 0 else ''
            rows.append((day, expiry, f'{int(strike) / 1000:.3f}', cp, price, code, close_price))
    for month, manifest in checks.items():
        for day, expected in manifest.items():
            if expected != observed[day].get(month, set()):
                bad.add(day)
    for day, actual in observed.items():
        if actual.keys() - {month for month, manifest in checks.items() if day in manifest}:
            bad.add(day)

    # SSE lists four live months. After the expiring month becomes unusable
    # that session has only three; its expiry-day listings are for the chain,
    # never for the VIX calculation. Do not silently skip any other maturity.
    expiry_days = set(expiries.values())
    accepted = {day for day in bar_days
                if day not in bad and len(active.get(day, ())) == (3 if day in expiry_days else 4)}
    if skipped := bar_days - accepted:
        print(f'Skipping {len(skipped)} SSE sessions without verified standard strips '
              f'({as_date(min(skipped))}..{as_date(max(skipped))})', file=sys.stderr)
    return sorted(row for row in rows if row[0] in accepted), zeros, sorted(accepted), sorted(bar_days)


def fetch_chain(etf, start, end, out, write_empty=True):
    start = max(start, LISTING_DATES[etf])
    (market_cache(etf) / 'risk').mkdir(parents=True, exist_ok=True)
    (market_cache(etf) / 'listing').mkdir(parents=True, exist_ok=True)
    path = CACHE / 'shqqday.zip'
    rows, zeros, accepted, bar_days, metadata, listings = [], 0, [], [], {}, {}
    if start <= end:
        if not path.is_file():
            download(path)
        weekday_end = end - timedelta(days=max(0, end.weekday() - 4))
        with zipfile.ZipFile(path) as archive:
            calendar, members, single_session = archive_calendar(archive)
        if calendar[-1] < ymd(weekday_end) and time.time() - path.stat().st_mtime >= 1800:
            try:
                download(path)
            except OSError as error:
                print(f'Using cached TDX archive through {as_date(calendar[-1])}: {error}', file=sys.stderr)
            else:
                with zipfile.ZipFile(path) as archive:
                    calendar, members, single_session = archive_calendar(archive)
        requested, metadata, listings, cutoffs = snapshots(etf, calendar, single_session, start, end)
        if requested:
            with zipfile.ZipFile(path) as archive:
                rows, zeros, accepted, bar_days = chain(etf, archive, calendar, members, requested, metadata,
                                                       listings, cutoffs)
    if accepted or write_empty:
        write_chain(out, rows)
    return list(map(as_date, accepted)), len(rows), zeros, len(metadata), len(listings), list(map(as_date, bar_days))


def write_chain(path, rows):
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as binary:
        tmp = Path(binary.name)
        try:
            with gzip.GzipFile(filename='', fileobj=binary, mode='wb', mtime=0) as compressed:
                with io.TextIOWrapper(compressed, encoding='ascii', newline='') as text:
                    out = csv.writer(text, lineterminator='\n')
                    out.writerow(HEADER)
                    out.writerows((as_date(day), as_date(expiry), strike, cp, settle, code, close)
                                  for day, expiry, strike, cp, settle, code, close in rows)
            binary.close()
            tmp.replace(path)
        finally:
            tmp.unlink(missing_ok=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('etf', choices=LISTING_DATES)
    parser.add_argument('--start', required=True, type=date.fromisoformat)
    parser.add_argument('--end', required=True, type=date.fromisoformat)
    parser.add_argument('--out', required=True, type=Path)
    args = parser.parse_args()
    if args.start > args.end:
        parser.error('--start must not follow --end')
    days, count, zeros, snapshots, listings, _ = fetch_chain(args.etf, args.start, args.end, args.out, write_empty=False)
    if not days:
        parser.error('no verified option sessions in requested dates; output not written')
    print(f'{args.out}: {count} rows, {len(days)} sessions ({days[0]}..{days[-1]}), '
          f'{zeros} zero settlements omitted; {snapshots} SSE risk snapshots and '
          f'{listings} listing releases checked', file=sys.stderr)


if __name__ == '__main__':
    try:
        main()
    except (OSError, ValueError, KeyError, zipfile.BadZipFile) as exc:
        sys.exit(f'fetch_sse_etf: {exc}')
