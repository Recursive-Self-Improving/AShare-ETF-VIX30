"""Dated SSE disclosures: requests, validated caches and snapshot selection."""
import json
import re
import sys
import time
from bisect import bisect_left
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import date, timedelta
from pathlib import Path
from urllib.parse import urlencode
from urllib.request import Request, urlopen

from ..files import temporary_output
from ..markets import ETFS
from .tdx import as_date as from_stamp
from .tdx import stamp as ymd

SSE_QUERY = 'https://query.sse.com.cn/commonQuery.do?'
RISK = 'SSE_ZQPZ_YSP_GGQQZSXT_YSHQ_QQFXZB_DATE_L'
PREINFO = 'SSE_ZQPZ_YSP_GGQQZSXT_XXPL_DRHY_SEARCH_L'
LISTED = 'SSE_ZQPZ_YSP_OPTZSXT_ADJUST_INFO_HYXG_SEARCH_L'
LISTING_DATES = {code: spec.listed for code, spec in ETFS.items() if spec.exchange == 'SSE'}
RISK_SYMBOLS = {code: ETFS[code].risk_symbol for code in LISTING_DATES}
ACTIONS_URL = 'https://fundf10.eastmoney.com/fhsp_510050.html'
SYMBOL = re.compile(r'(510050|588000)([CP])([0-9]{4})([A-Z])([0-9]{5})')


def as_date(yyyymmdd: int | str) -> date:
    """Validate the exchange format before converting a JSON value to a date."""
    digits = str(yyyymmdd)
    if not re.fullmatch(r'[0-9]{8}', digits):
        raise ValueError(f'Expected an eight-digit SSE date, got {yyyymmdd!r}')
    return from_stamp(int(digits))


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


def contract_fields(etf, row):
    code = row['SECURITY_ID']
    symbol = row['CONTRACT_ID']
    match = SYMBOL.fullmatch(symbol)
    if not re.fullmatch(r'[0-9]{8}', code) or not match or match[1] != etf:
        raise ValueError(f'unexpected {etf} contract: {code} {symbol}')
    return code, match.groups()[1:]


def _store(path: Path, payload: bytes) -> None:
    with temporary_output(path) as tmp:
        tmp.write_bytes(payload)


def risk_snapshot(etf, day, cache, query):
    path = cache / 'risk' / f'{day:%Y%m%d}.json'
    cached = path.is_file()
    if cached:
        rows = json.loads(path.read_bytes())['result']
    else:
        payload, rows = query(RISK, trade_date=day.strftime('%Y%m%d'), contractSymbol=RISK_SYMBOLS[etf])
    if not rows or any(row['TRADE_DATE'] != day.isoformat() for row in rows):
        raise ValueError(f'empty or misdated SSE risk snapshot for {day}')
    contracts = dict(contract_fields(etf, row) for row in rows)
    if len(contracts) != len(rows):
        raise ValueError(f'duplicate SSE contract IDs on {day}')
    if not cached:
        _store(path, payload)
    return contracts


def expiry_day_listings(etf, day, cache, query):
    date_code = day.strftime('%Y%m%d')
    path = cache / 'listing' / f'{date_code}-HYXG.json'
    cached = path.is_file()
    if cached:
        rows = json.loads(path.read_bytes())['result']
    else:
        payload, rows = query(LISTED, adjustDate=date_code, securityCode=etf)
    contracts = {}
    for row in rows:
        code, fields = contract_fields(etf, row)
        if row['ADJUST_DATE'] != date_code or row['START_DATE'] != date_code:
            raise ValueError(f'misdated SSE listing {code} for {day}')
        if row['EXPIRE_DATE'] == date_code:
            if fields[2] == 'M' and row['CONTRACT_UNIT'] != '10000':
                raise ValueError(f'nonstandard SSE M contract: {code}')
            contracts[code] = fields
    if not cached:
        _store(path, payload)
    return contracts


def _expiry_dates(etf, rows):
    expiries: dict[str, date] = {}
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
    return expiries


def future_expiries(etf, months, cache, query):
    path = cache / 'preinfo.json'
    if path.is_file():
        expiries = _expiry_dates(etf, json.loads(path.read_bytes())['result'])
        if months <= expiries.keys():
            return expiries
    payload, rows = query(PREINFO, securityId=etf)
    expiries = _expiry_dates(etf, rows)
    if missing := months - expiries.keys():
        raise ValueError(f'no explicit SSE expiry date for {sorted(missing)}')
    _store(path, payload)
    return expiries


def action_days(first, last):
    req = Request(ACTIONS_URL, headers={'User-Agent': 'Mozilla/5.0'})
    with urlopen(req, timeout=20) as response:
        html = response.read().decode('utf-8')
    dates = set()
    for table, column in (('cfxq', 2), ('fhxq', 1)):
        body = re.search(rf'<table[^>]*\b{table}\b[^>]*>.*?<tbody>(.*?)</tbody>', html, re.DOTALL)
        if not body:
            raise ValueError(f'missing 510050 corporate action table: {table}')
        rows = re.findall(r'<tr>(.*?)</tr>', body[1], re.DOTALL)
        if not rows:
            raise ValueError(f'empty 510050 corporate action table: {table}')
        for row in rows:
            cells = re.findall(r'<td>(.*?)</td>', row, re.DOTALL)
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


@dataclass(frozen=True)
class SnapshotPlan:
    risk: list[date]
    listings: list[date]
    actions: list[tuple[date, date]]
    fallback: dict[date, date]


def plan_snapshots(calendar: list[int], requested: list[int], single_session: set[int],
                   ex_dates: list[int]) -> SnapshotPlan:
    """Select expiry eves, special listings, adjustment pairs and eligible fallback dates."""
    selected = {requested[0], requested[-1]}
    listings = set()
    fallback_days = {requested[-1]}
    for month in {str(day)[2:6] for day in requested}:
        index = bisect_left(calendar, ymd(nominal_expiry(month)))
        if index == len(calendar) or not requested[0] <= calendar[index] <= requested[-1]:
            continue
        # The expiry-day risk release drops expiring contracts. An expiry-day
        # strike addition (波动加挂) only appears in the listing release.
        if index:
            selected.add(calendar[index - 1])
            fallback_days.add(calendar[index - 1])
        if calendar[index] in single_session:
            listings.add(calendar[index])
    actions = []
    for day in ex_dates:
        index = bisect_left(calendar, day)
        if not index or index == len(calendar) or calendar[index] != day:
            raise ValueError(f'510050 corporate action outside SSE trading calendar: {day}')
        actions.append((as_date(calendar[index - 1]), as_date(day)))
        selected.update((calendar[index - 1], day))
    fallback = {}
    for day in fallback_days:
        index = bisect_left(calendar, day)
        if index and calendar[index - 1] >= requested[0] and calendar[index - 1] not in selected:
            fallback[as_date(day)] = as_date(calendar[index - 1])
    return SnapshotPlan(sorted(map(as_date, selected)), sorted(map(as_date, listings)), actions, fallback)


def fetch_snapshots(etf, plan, *, risk, listings):
    def optional(fetch, day):
        try:
            return fetch(etf, day)
        except (OSError, ValueError) as error:
            print(f'Skipping unavailable SSE metadata for {day}: {error}', file=sys.stderr)
            return None

    def available(pool, fetch, days):
        results = pool.map(lambda day: optional(fetch, day), days)
        return {day: data for day, data in zip(days, results) if data is not None}

    with ThreadPoolExecutor(max_workers=3) as pool:
        metadata = available(pool, risk, plan.risk)
        fallback = sorted(previous for day, previous in plan.fallback.items() if day not in metadata)
        metadata.update(available(pool, risk, fallback))
        released = available(pool, listings, plan.listings)
    return metadata, released
