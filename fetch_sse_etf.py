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
import os
import sys
import zipfile
from bisect import bisect_left, bisect_right
from datetime import date
from pathlib import Path

from vix30.files import write_chain_csv
from vix30.markets import CHAIN_FIELDS as HEADER
from vix30.sources import sse as disclosures
from vix30.sources.sse import (
    ACTIONS_URL,
    LISTED,
    LISTING_DATES,
    PREINFO,
    RISK,
    RISK_SYMBOLS,
    SSE_QUERY,
    SYMBOL,
    action_days,
    adjustment_cutoffs,
    as_date,
    contract_fields,
    nominal_expiry,
    sse,
)
from vix30.sources.sse_chain import MEMBER, archive_calendar, expiry_dates, standard_contracts, verified_chain
from vix30.sources.tdx import BAR as RECORD
from vix30.sources.tdx import download_zip, needs_refresh
from vix30.sources.tdx import stamp as ymd

ARCHIVE = 'https://www.tdx.com.cn/products/data/data/vipdoc/shqqday.zip'
CACHE = Path(os.environ.get('XDG_CACHE_HOME', Path.home() / '.cache')) / 'fetch_star50'

__all__ = [
    'ACTIONS_URL', 'ARCHIVE', 'CACHE', 'HEADER', 'LISTED', 'LISTING_DATES', 'MEMBER', 'PREINFO', 'RECORD',
    'RISK', 'RISK_SYMBOLS', 'SSE_QUERY', 'SYMBOL', 'action_days', 'adjustment_cutoffs', 'archive_calendar',
    'as_date', 'chain', 'contract_fields', 'download', 'expiry_day_listings', 'fetch_chain', 'future_expiries',
    'main', 'market_cache', 'nominal_expiry', 'risk_snapshot', 'snapshots', 'sse', 'write_chain', 'ymd',
]


def market_cache(etf):
    return CACHE if etf == '588000' else CACHE / etf


def risk_snapshot(etf, day):
    return disclosures.risk_snapshot(etf, day, market_cache(etf), sse)


def expiry_day_listings(etf, day):
    return disclosures.expiry_day_listings(etf, day, market_cache(etf), sse)


def future_expiries(etf, months):
    return disclosures.future_expiries(etf, months, market_cache(etf), sse)


def download(path):
    download_zip(ARCHIVE, path, timeout=30)


def snapshots(etf, calendar, single_session, start, end):
    requested = calendar[bisect_left(calendar, ymd(start)):bisect_right(calendar, ymd(end))]
    if not requested:
        return [], {}, {}, {}
    actions = action_days(requested[0], requested[-1]) if etf == '510050' else []
    plan = disclosures.plan_snapshots(calendar, requested, single_session, actions)
    metadata, listings = disclosures.fetch_snapshots(etf, plan, risk=risk_snapshot, listings=expiry_day_listings)
    return requested, metadata, listings, adjustment_cutoffs(metadata, plan.actions)


def chain(etf, archive, calendar, members, requested, metadata, listings, cutoffs):
    standard = standard_contracts(metadata, listings, cutoffs)
    months = {fields[1] for fields in standard.values()}
    expiries = expiry_dates(calendar, months, lambda pending: future_expiries(etf, pending))
    return verified_chain(archive, members, requested, metadata, standard, cutoffs, expiries)


def fetch_chain(etf, start, end, out, write_empty=True):
    start = max(start, LISTING_DATES[etf])
    (market_cache(etf) / 'risk').mkdir(parents=True, exist_ok=True)
    (market_cache(etf) / 'listing').mkdir(parents=True, exist_ok=True)
    path = CACHE / 'shqqday.zip'
    rows, zeros, accepted, requested, metadata, listings = [], 0, [], [], {}, {}
    if start <= end:
        if not path.is_file():
            download(path)
        with zipfile.ZipFile(path) as archive:
            calendar, members, single_session = archive_calendar(archive)
        if needs_refresh(path, as_date(calendar[-1]), end):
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
                rows, zeros, accepted = chain(etf, archive, calendar, members, requested, metadata, listings, cutoffs)
    if accepted or write_empty:
        write_chain(out, rows)
    return list(map(as_date, accepted)), len(rows), zeros, len(metadata), len(listings), list(map(as_date, requested))


def write_chain(path, rows):
    write_chain_csv(path, ((as_date(day), as_date(expiry), strike, cp, settle, code, close)
                           for day, expiry, strike, cp, settle, code, close in rows))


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
