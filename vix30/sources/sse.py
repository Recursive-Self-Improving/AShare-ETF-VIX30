"""Dated SSE disclosures, validation and snapshot selection."""
import json, re, sys, time
from bisect import bisect_left
from collections import namedtuple
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from datetime import date, timedelta
from http.client import IncompleteRead
from urllib.error import HTTPError
from urllib.parse import urlencode
from urllib.request import Request, urlopen
from ..files import temporary_output
from ..markets import ETFS
from ..progress import detail
from .tdx import as_date as from_stamp, stamp as ymd

SSE_QUERY = 'https://query.sse.com.cn/commonQuery.do?'
RISK = 'SSE_ZQPZ_YSP_GGQQZSXT_YSHQ_QQFXZB_DATE_L'
PREINFO = 'SSE_ZQPZ_YSP_GGQQZSXT_XXPL_DRHY_SEARCH_L'
LISTED = 'SSE_ZQPZ_YSP_OPTZSXT_ADJUST_INFO_HYXG_SEARCH_L'
LISTING_DATES = {code: spec.listed for code, spec in ETFS.items() if spec.exchange == 'SSE'}
RISK_SYMBOLS = {code: ETFS[code].risk_symbol for code in LISTING_DATES}
ACTIONS_URL = 'https://fundf10.eastmoney.com/fhsp_510050.html'
ACTION_ATTEMPTS = 3
SYMBOL = re.compile(r'(510050|588000)([CP])([0-9]{4})([A-Z])([0-9]{5})')
SnapshotPlan = namedtuple('SnapshotPlan', 'risk listings actions fallback')

def as_date(yyyymmdd: int | str) -> date:
    digits = str(yyyymmdd)
    if not re.fullmatch(r'[0-9]{8}', digits):
        raise ValueError(f'Expected an eight-digit SSE date, got {yyyymmdd!r}')
    return from_stamp(int(digits))

def nominal_expiry(month):
    first = date(2000 + int(month[:2]), int(month[2:]), 1)
    return first + timedelta(days=(2 - first.weekday()) % 7 + 21)

def expiry_sessions(calendar, months):
    """Fourth Wednesday, shifted to the next trading session where known."""
    positions = ((m, bisect_left(calendar, ymd(nominal_expiry(m)))) for m in months)
    return {m: calendar[i] for m, i in positions if i < len(calendar)}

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

def contract_fields(etf, row):
    code, symbol = row['SECURITY_ID'], row['CONTRACT_ID']
    match = SYMBOL.fullmatch(symbol)
    if not re.fullmatch(r'[0-9]{8}', code) or not match or match[1] != etf:
        raise ValueError(f'unexpected {etf} contract: {code} {symbol}')
    return code, match.groups()[1:]

@contextmanager
def _release(path, query, sql_id, **params):
    """Commit a new release only after the caller validates every row."""
    if sql_id != PREINFO and path.is_file():
        yield json.loads(path.read_bytes())['result']
    else:
        payload, rows = query(sql_id, **params)
        yield rows
        with temporary_output(path) as tmp:
            tmp.write_bytes(payload)

def risk_snapshot(etf, day, cache, query):
    stamp = day.strftime('%Y%m%d')
    path = cache / 'risk' / f'{stamp}.json'
    with _release(path, query, RISK, trade_date=stamp, contractSymbol=RISK_SYMBOLS[etf]) as rows:
        if not rows or any(row['TRADE_DATE'] != day.isoformat() for row in rows):
            raise ValueError(f'empty or misdated SSE risk snapshot for {day}')
        contracts = dict(contract_fields(etf, row) for row in rows)
        if len(contracts) != len(rows): raise ValueError(f'duplicate SSE contract IDs on {day}')
        return contracts

def expiry_day_listings(etf, day, cache, query):
    stamp = day.strftime('%Y%m%d')
    path = cache / 'listing' / f'{stamp}-HYXG.json'
    contracts = {}
    with _release(path, query, LISTED, adjustDate=stamp, securityCode=etf) as rows:
        for row in rows:
            code, fields = contract_fields(etf, row)
            if row['ADJUST_DATE'] != stamp or row['START_DATE'] != stamp:
                raise ValueError(f'misdated SSE listing {code} for {day}')
            if row['EXPIRE_DATE'] == stamp:
                if fields[2] == 'M' and row['CONTRACT_UNIT'] != '10000':
                    raise ValueError(f'nonstandard SSE M contract: {code}')
                contracts[code] = fields
    return contracts

def _expiry_dates(etf, rows):
    expiries = {}
    for row in rows:
        _, (_, month, marker, _) = contract_fields(etf, row)
        if marker != 'M': continue
        if row['CONTRACT_UNIT'] != '10000' or row['CHANGEFLAG'] != '否':
            raise ValueError(f'nonstandard SSE M contract: {row["CONTRACT_ID"]}')
        expiry = as_date(row['EXPIRE_DATE'])
        if expiries.setdefault(month, expiry) != expiry:
            raise ValueError(f'conflicting SSE expiry dates for {month}')
    return expiries

def future_expiries(etf, months, cache, query):
    path = cache / 'preinfo.json'
    if path.is_file():
        expiries = _expiry_dates(etf, json.loads(path.read_bytes())['result'])
        if months <= expiries.keys(): return expiries
    with _release(path, query, PREINFO, securityId=etf) as rows:
        expiries = _expiry_dates(etf, rows)
        if missing := months - expiries.keys():
            raise ValueError(f'no explicit SSE expiry date for {sorted(missing)}')
        return expiries

def _action_dates(html):
    """Validate both full-history tables before filtering to the requested sessions."""
    dates = set()
    for table, column in (('cfxq', 2), ('fhxq', 1)):
        section = re.search(rf'<table[^>]*\b{table}\b[^>]*>(.*?)</table>', html, re.DOTALL)
        body = section and re.search(r'<tbody>(.*?)</tbody>', section[1], re.DOTALL)
        if not body: raise ValueError(f'missing table body: {table}')
        rows = re.findall(r'<tr\b[^>]*>(.*?)</tr>', body[1], re.DOTALL)
        if not rows: raise ValueError(f'empty table: {table}')
        for row in rows:
            # Eastmoney sometimes serves a placeholder even though 510050 has paid dividends.
            if '暂无分红信息' in row:
                raise ValueError(f'{table}: 暂无分红信息')
            cells = re.findall(r'<td\b[^>]*>(.*?)</td>', row, re.DOTALL)
            if len(cells) <= column:
                raise ValueError(f'malformed {table} row: {row[:160]}')
            dates.add(ymd(date.fromisoformat(cells[column].strip())))
    return dates

def action_days(first, last):
    req = Request(ACTIONS_URL, headers={'User-Agent': 'Mozilla/5.0'})
    for attempt in range(1, ACTION_ATTEMPTS + 1):
        try:
            with urlopen(req, timeout=20) as response:
                html = response.read().decode('utf-8')
            dates = _action_dates(html)
        except (OSError, IncompleteRead, ValueError) as error:
            if isinstance(error, HTTPError):
                if error.code not in (408, 429, 500, 502, 503, 504): raise
                error.close()
            message = f'Eastmoney 510050 corporate actions ({attempt}/{ACTION_ATTEMPTS}): {error}'
            if attempt == ACTION_ATTEMPTS:
                raise ValueError(message) from error
            print(f'{message}, retrying', file=sys.stderr)
            time.sleep(attempt)
        else:
            return sorted(d for d in dates if first <= d <= last)

def adjustment_cutoffs(metadata, actions):
    cutoffs = {}
    for before, after in actions:
        previous, current = metadata[before], metadata[after]
        for code, fields in previous.items():
            if fields[2] != 'M': continue
            if code in current and current[code][2] == 'M':
                raise ValueError(f'510050 contract {code} was not adjusted on {after}')
            cutoffs[code] = ymd(after)
    return cutoffs

def plan_snapshots(calendar, requested, single_session, ex_dates):
    first, last = requested[0], requested[-1]
    previous = dict(zip(calendar[1:], calendar))
    expiries = expiry_sessions(calendar, {str(day)[2:6] for day in requested})
    expiry_days = {d for d in expiries.values() if first <= d <= last}
    # Expiring contracts disappear from risk releases. New expiry-day strikes only appear in listings.
    optional = {last} | {previous[d] for d in expiry_days if d in previous}
    selected = optional | {first}
    actions = []
    for day in ex_dates:
        if day not in previous:
            raise ValueError(f'510050 corporate action outside SSE trading calendar: {day}')
        actions.append((as_date(previous[day]), as_date(day)))
        selected.update((previous[day], day))
    fallback = {as_date(d): as_date(previous[d]) for d in optional
                if previous.get(d, 0) >= first and previous[d] not in selected}
    listings = expiry_days.intersection(single_session)
    return SnapshotPlan(sorted(map(as_date, selected)), sorted(map(as_date, listings)), actions, fallback)

def fetch_snapshots(etf, plan, *, risk, listings):
    def available(fetch, days, label):
        def read(day):
            try:
                return fetch(etf, day)
            except (OSError, ValueError) as error:
                print(f'Skipping unavailable SSE metadata for {day}: {error}', file=sys.stderr)
        # Report the date on the caller thread before waiting for its ordered result.
        results = pool.map(read, days)
        releases = {}
        for i, day in enumerate(days, 1):
            detail(f'读取上交所{label} {i}/{len(days)}（{day}）', periodic_only=True)
            result = next(results)
            if result is not None: releases[day] = result
        return releases

    with ThreadPoolExecutor(max_workers=3) as pool:
        metadata = available(risk, plan.risk, '风险快照')
        fallback = sorted(prev for d, prev in plan.fallback.items() if d not in metadata)
        metadata.update(available(risk, fallback, '备用风险快照'))
        return metadata, available(listings, plan.listings, '挂牌公告')
