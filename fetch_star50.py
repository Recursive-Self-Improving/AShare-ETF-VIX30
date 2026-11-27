#!/usr/bin/env python3
"""Download standard SSE 588000 option settlements. Python 3.10+, stdlib only.

Caches the broker bulk archive and dated SSE disclosures in $XDG_CACHE_HOME
(default ~/.cache)/fetch_star50. Only 588000 trading codes with marker M are
eligible; zero expiry-day settlements are excluded from the positive chain.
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
RECORD = struct.Struct('<IffffIIf')
MEMBER = re.compile(r'8#([0-9]{8})\.day')
SYMBOL = re.compile(r'588000([CP])([0-9]{4})([A-Z])([0-9]{5})')
HEADER = ('trade_date', 'expiry', 'strike', 'cp', 'settle', 'contract_code')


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


def contract_fields(row):
    code = row['SECURITY_ID']
    symbol = row['CONTRACT_ID']
    match = SYMBOL.fullmatch(symbol)
    if not re.fullmatch(r'[0-9]{8}', code) or not match:
        raise ValueError(f'unexpected 588000 contract: {code} {symbol}')
    return code, match.groups()


def risk_snapshot(day):
    path = CACHE / 'risk' / f'{day:%Y%m%d}.json'
    if path.is_file():
        rows = json.loads(path.read_bytes())['result']
    else:
        payload, rows = sse(RISK, trade_date=day.strftime('%Y%m%d'), contractSymbol='科创50')
    if not rows or any(row['TRADE_DATE'] != day.isoformat() for row in rows):
        raise ValueError(f'empty or misdated SSE risk snapshot for {day}')
    contracts = dict(map(contract_fields, rows))
    if len(contracts) != len(rows):
        raise ValueError(f'duplicate SSE contract IDs on {day}')
    if not path.is_file():
        path.write_bytes(payload)
    return contracts


def expiry_day_listings(day):
    date_code = day.strftime('%Y%m%d')
    path = CACHE / 'listing' / f'{date_code}-HYXG.json'
    if path.is_file():
        rows = json.loads(path.read_bytes())['result']
    else:
        payload, rows = sse(LISTED, adjustDate=date_code, securityCode='588000')
    contracts = {}
    for row in rows:
        code, fields = contract_fields(row)
        if row['ADJUST_DATE'] != date_code or row['START_DATE'] != date_code:
            raise ValueError(f'misdated SSE listing {code} for {day}')
        if row['EXPIRE_DATE'] == date_code:
            if fields[2] == 'M' and row['CONTRACT_UNIT'] != '10000':
                raise ValueError(f'nonstandard SSE M contract: {code}')
            contracts[code] = fields
    if not path.is_file():
        path.write_bytes(payload)
    return contracts


def future_expiries(months):
    path = CACHE / 'preinfo.json'
    for cached in ([True, False] if path.is_file() else [False]):
        if cached:
            rows = json.loads(path.read_bytes())['result']
        else:
            payload, rows = sse(PREINFO, securityId='588000')
        expiries = {}
        for row in rows:
            _, (_, month, marker, _) = contract_fields(row)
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


def snapshots(calendar, single_session, start, end):
    requested = calendar[bisect.bisect_left(calendar, ymd(start)):bisect.bisect_right(calendar, ymd(end))]
    if not requested:
        raise ValueError('no SSE trading sessions in requested range')
    selected = {requested[0], requested[-1]}
    listing_days = set()
    for month in {str(day)[2:6] for day in requested}:
        index = bisect.bisect_left(calendar, ymd(nominal_expiry(month)))
        if index < len(calendar) and requested[0] <= calendar[index] <= requested[-1]:
            # Expiring options are absent from the risk release on expiry itself.
            selected.add(calendar[index - 1])
            # A strike can be added on expiry itself (波动加挂), so neither
            # the expiry-eve nor expiry-day risk release contains it.
            if calendar[index] in single_session:
                listing_days.add(calendar[index])
    selected = sorted(map(as_date, selected))
    listing_days = sorted(map(as_date, listing_days))
    with ThreadPoolExecutor(max_workers=3) as pool:
        metadata = dict(zip(selected, pool.map(risk_snapshot, selected)))
        listings = dict(zip(listing_days, pool.map(expiry_day_listings, listing_days)))
    return requested, metadata, listings


def chain(archive, calendar, members, requested, metadata, listings):
    contracts = {}
    for snapshot in (*metadata.values(), *listings.values()):
        for code, fields in snapshot.items():
            if contracts.setdefault(code, fields) != fields:
                raise ValueError(f'SSE contract changed terms: {code}; cannot infer the adjustment date')
    standard = {code: fields for code, fields in contracts.items() if fields[2] == 'M'}
    expiries = {}
    months = {fields[1] for fields in standard.values()}
    for month in months:
        index = bisect.bisect_left(calendar, ymd(nominal_expiry(month)))
        if index < len(calendar):
            expiries[month] = calendar[index]
    if pending := months - expiries.keys():
        expiries.update((month, ymd(expiry)) for month, expiry in future_expiries(pending).items() if month in pending)

    observed = {ymd(day): set() for day in metadata}
    rows = []
    first, last = requested[0], requested[-1]
    zeros = 0
    for code, (cp, month, _, strike) in standard.items():
        expiry = expiries[month]
        prices = [(row[0], row[7]) for row in RECORD.iter_unpack(archive.read(members[code]))]
        dates = [day for day, _ in prices]
        if (not dates or dates != sorted(set(dates)) or dates[-1] != min(expiry, calendar[-1])):
            raise ValueError(f'TDX lifecycle does not match SSE expiry/calendar: {code}, expiry {expiry}')
        if dates != calendar[bisect.bisect_left(calendar, dates[0]):bisect.bisect_right(calendar, dates[-1])]:
            raise ValueError(f'TDX contract has missing sessions: {code}')
        for day, settle in prices:
            if day in observed:
                observed[day].add(code)
            if not first <= day <= last:
                continue
            if not math.isfinite(settle) or settle < 0:
                raise ValueError(f'invalid TDX settlement for {code} on {day}: {settle}')
            # SSE's tick size is 0.0001 yuan; remove binary float32 representation noise.
            price = f'{settle:.4f}'
            if price == '0.0000':
                if day != expiry:
                    raise ValueError(f'zero TDX settlement before expiry for {code} on {day}')
                zeros += 1
                continue
            rows.append((day, expiry, f'{int(strike) / 1000:.3f}', cp, price, code))
    for day, snapshot in metadata.items():
        day_code = ymd(day)
        expected = {code for code in observed[day_code] if expiries[standard[code][1]] > day_code}
        actual = {code for code, fields in snapshot.items() if fields[2] == 'M'}
        if expected != actual:
            raise ValueError(f'SSE/TDX contract mismatch on {day}: TDX only {sorted(expected - actual)}, SSE only {sorted(actual - expected)}')
    if {row[0] for row in rows} != set(requested):
        raise ValueError('one or more requested sessions have no positive 588000 settlement')
    return sorted(rows), zeros


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('--start', required=True, type=date.fromisoformat)
    parser.add_argument('--end', required=True, type=date.fromisoformat)
    parser.add_argument('--out', required=True, type=Path)
    args = parser.parse_args()
    if args.start > args.end:
        parser.error('--start must not follow --end')
    (CACHE / 'risk').mkdir(parents=True, exist_ok=True)
    (CACHE / 'listing').mkdir(parents=True, exist_ok=True)
    path = CACHE / 'shqqday.zip'
    if not path.is_file():
        download(path)
    weekday_end = args.end - timedelta(days=max(0, args.end.weekday() - 4))
    with zipfile.ZipFile(path) as archive:
        calendar, members, single_session = archive_calendar(archive)
    if calendar[-1] < ymd(weekday_end):
        download(path)
        with zipfile.ZipFile(path) as archive:
            calendar, members, single_session = archive_calendar(archive)
        if calendar[-1] < ymd(weekday_end):
            raise ValueError(f'TDX archive ends {as_date(calendar[-1])}, before requested end {args.end}')
    requested, metadata, listings = snapshots(calendar, single_session, args.start, args.end)
    with zipfile.ZipFile(path) as archive:
        rows, zeros = chain(archive, calendar, members, requested, metadata, listings)
    with tempfile.NamedTemporaryFile(dir=args.out.parent, delete=False) as binary:
        tmp = Path(binary.name)
        try:
            with gzip.GzipFile(filename='', fileobj=binary, mode='wb', mtime=0) as compressed:
                with io.TextIOWrapper(compressed, encoding='ascii', newline='') as text:
                    out = csv.writer(text, lineterminator='\n')
                    out.writerow(HEADER)
                    out.writerows((as_date(day), as_date(expiry), strike, cp, settle, code)
                                  for day, expiry, strike, cp, settle, code in rows)
            binary.close()
            tmp.replace(args.out)
        finally:
            tmp.unlink(missing_ok=True)
    print(f'{args.out}: {len(rows)} rows, {len(requested)} sessions ({as_date(requested[0])}..'
          f'{as_date(requested[-1])}), {zeros} zero settlements omitted; '
          f'{len(metadata)} SSE risk snapshots and {len(listings)} listing releases checked', file=sys.stderr)


if __name__ == '__main__':
    try:
        main()
    except (OSError, ValueError, KeyError, zipfile.BadZipFile) as exc:
        sys.exit(f'fetch_star50: {exc}')
