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

import sys
from bisect import bisect_left, bisect_right
from zipfile import BadZipFile, ZipFile
from vix30.files import write_chain_csv
from vix30.markets import CHAIN_FIELDS as HEADER
from vix30.progress import detail
from vix30.sources import sse as disclosures
from vix30.sources.sse import (ACTIONS_URL, LISTED, LISTING_DATES, PREINFO, RISK, RISK_SYMBOLS, SSE_QUERY, SYMBOL,
                               action_days, adjustment_cutoffs, as_date, contract_fields, nominal_expiry, sse)
from vix30.sources.sse_chain import MEMBER, archive_calendar, expiry_dates, standard_contracts, verified_chain
from vix30.sources.tdx import BAR as RECORD, CACHE_HOME, TDX_ROOT, archive_info, chain_parser, download_zip, stamp as ymd

ARCHIVE = TDX_ROOT + 'shqqday.zip'
CACHE = CACHE_HOME / 'fetch_star50'

__all__ = ['ACTIONS_URL', 'ARCHIVE', 'CACHE', 'HEADER', 'LISTED', 'LISTING_DATES', 'MEMBER', 'PREINFO', 'RECORD',
           'RISK', 'RISK_SYMBOLS', 'SSE_QUERY', 'SYMBOL', 'action_days', 'adjustment_cutoffs', 'archive_calendar',
           'as_date', 'chain', 'contract_fields', 'download', 'expiry_day_listings', 'fetch_chain',
           'future_expiries', 'main', 'market_cache', 'nominal_expiry', 'risk_snapshot', 'snapshots', 'sse',
           'write_chain', 'ymd']

def market_cache(etf): return CACHE if etf == '588000' else CACHE / etf
def download(path): download_zip(ARCHIVE, path, timeout=30)
def risk_snapshot(etf, day): return disclosures.risk_snapshot(etf, day, market_cache(etf), sse)
def expiry_day_listings(etf, day): return disclosures.expiry_day_listings(etf, day, market_cache(etf), sse)
def future_expiries(etf, months): return disclosures.future_expiries(etf, months, market_cache(etf), sse)

def snapshots(etf, calendar, single_session, start, end):
    requested = calendar[bisect_left(calendar, ymd(start)):bisect_right(calendar, ymd(end))]
    if not requested: return [], {}, {}, {}
    actions = []
    if etf == '510050':
        detail('读取东方财富分红和拆分记录')
        actions = action_days(requested[0], requested[-1])
    plan = disclosures.plan_snapshots(calendar, requested, single_session, actions)
    detail(f'读取上交所披露，风险快照 {len(plan.risk)} 份，挂牌公告 {len(plan.listings)} 份')
    metadata, listings = disclosures.fetch_snapshots(etf, plan, risk=risk_snapshot, listings=expiry_day_listings)
    return requested, metadata, listings, adjustment_cutoffs(metadata, plan.actions)

def chain(etf, archive, calendar, members, requested, metadata, listings, cutoffs):
    standard = standard_contracts(metadata, listings, cutoffs)
    months = {fields[1] for fields in standard.values()}
    expiries = expiry_dates(calendar, months, lambda pending: future_expiries(etf, pending))
    return verified_chain(archive, members, requested, metadata, standard, cutoffs, expiries)

def _calendar(path):
    with ZipFile(path) as archive:
        info = archive_calendar(archive)
        return as_date(info[0][-1]), info

def fetch_chain(etf, start, end, out, write_empty=True):
    start = max(start, LISTING_DATES[etf])
    for folder in ('risk', 'listing'):
        (market_cache(etf) / folder).mkdir(parents=True, exist_ok=True)
    path = CACHE / 'shqqday.zip'
    rows, zeros, accepted, requested, metadata, listings = [], 0, [], [], {}, {}
    if start <= end:
        detail(f'读取通达信行情 {path.name}')
        _, (calendar, members, single) = archive_info(path, end, download, _calendar)
        requested, metadata, listings, cutoffs = snapshots(etf, calendar, single, start, end)
        if requested:
            detail(f'核验 {len(requested)} 个交易日的标准合约和行情')
            with ZipFile(path) as archive:
                rows, zeros, accepted = chain(etf, archive, calendar, members, requested, metadata, listings, cutoffs)
    if accepted or write_empty:
        detail(f'写入期权链，行情 {len(rows)} 条')
        write_chain(out, rows)
    return list(map(as_date, accepted)), len(rows), zeros, len(metadata), len(listings), list(map(as_date, requested))

def write_chain(path, rows):
    dated = ((as_date(day), as_date(expiry), strike, cp, settle, code, close)
             for day, expiry, strike, cp, settle, code, close in rows)
    write_chain_csv(path, dated)

def main():
    parser = chain_parser(__doc__, LISTING_DATES)
    args = parser.parse_args()
    if args.start > args.end: parser.error('--start must not follow --end')
    days, count, zeros, snapshots, listings, _ = fetch_chain(**vars(args), write_empty=False)
    if not days:
        parser.error('no verified option sessions in requested dates; output not written')
    print(f'{args.out}: {count} rows, {len(days)} sessions ({days[0]}..{days[-1]}), '
          f'{zeros} zero settlements omitted; {snapshots} SSE risk snapshots and '
          f'{listings} listing releases checked', file=sys.stderr)

if __name__ == '__main__':
    try:
        main()
    except (OSError, ValueError, KeyError, BadZipFile) as exc:
        sys.exit(f'fetch_sse_etf: {exc}')
