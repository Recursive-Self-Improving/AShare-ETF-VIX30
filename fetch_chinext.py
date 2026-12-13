#!/usr/bin/env python3
"""Build the SZSE 159915 option chain from Tongdaxin daily settlements and closes.

Sources: https://www.tdx.com.cn/article/alldata.html and SZSE's 合约变更
report (option_hybg, listings tab1 and adjustments tab3). The last float in
each 32-byte option bar is settlement, not the OHLC close at byte offset 16.
"""
import argparse
import os
import sys
from datetime import date
from pathlib import Path
from urllib.parse import urlencode

from vix30.files import write_chain_csv
from vix30.markets import CHAIN_FIELDS as FIELDS
from vix30.markets import LISTING_DATES, coverage_path
from vix30.sources.szse import (
    ADJUSTMENT_FIELDS,
    LISTING_FIELDS,
    SERIES,
    archive_end,
    report_end,
    settlements,
    spreadsheet,
    standard_contracts,
    write_coverage,
)
from vix30.sources.tdx import BAR, as_date, download_zip, needs_refresh, stamp

TDX = 'https://www.tdx.com.cn/products/data/data/vipdoc/szqqday.zip'
SZSE = 'https://www.szse.cn/api/report/ShowReport'
LISTED = LISTING_DATES['159915']
CACHE = Path(os.environ.get('XDG_CACHE_HOME', Path.home() / '.cache')) / 'szse-option-159915'

__all__ = [
    'BAR', 'CACHE', 'FIELDS', 'LISTED', 'SERIES', 'SZSE', 'TDX', 'archive_end', 'as_date', 'contracts',
    'coverage_path', 'dated_report', 'download', 'fetch_chain', 'main', 'report_end', 'settlements',
    'spreadsheet', 'stamp', 'write_coverage',
]


def download(url, path, refresh=False):
    if refresh or not path.is_file():
        download_zip(url, path, timeout=60)
    return path


def dated_report(tab, end, path):
    query = urlencode(dict(SHOWTYPE='xlsx', CATALOGID='option_hybg', TABKEY=tab,
                           txtKsrq=LISTED.isoformat(), txtZzrq=end.isoformat()))
    return download(f'{SZSE}?{query}', path)


def contracts(cache, start, end):
    cutoff = report_end(cache, end)
    changes = dated_report('tab3', cutoff, cache / f'adjustments-{cutoff}.xlsx')
    listings = dated_report('tab1', cutoff, cache / f'listings-{cutoff}.xlsx')
    return standard_contracts(spreadsheet(changes, ADJUSTMENT_FIELDS),
                              spreadsheet(listings, LISTING_FIELDS), start, end)


def fetch_chain(start, end, out, cache=CACHE, refresh=False, write_empty=True):
    cache.mkdir(parents=True, exist_ok=True)
    path = cache / 'szqqday.zip'
    if start <= end:
        archive = download(TDX, path, refresh)
        latest = as_date(archive_end(archive))
        if not refresh and needs_refresh(path, latest, end):
            try:
                download(TDX, path, refresh=True)
            except OSError as error:
                print(f'Using cached TDX archive through {latest}: {error}', file=sys.stderr)
            else:
                latest = as_date(archive_end(archive))
        end = min(end, latest)
    metadata = contracts(cache, start, end) if start <= end else {}
    rows, days, missing, zeros = settlements(path, metadata) if metadata else ([], [], [], 0)
    if days or write_empty:
        rows.sort()
        write_chain_csv(out, rows)
        write_coverage(out, metadata, days)
    return days, len(rows), missing, zeros


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--start', required=True, type=date.fromisoformat)
    parser.add_argument('--end', required=True, type=date.fromisoformat)
    parser.add_argument('--out', required=True, type=Path)
    parser.add_argument('--cache', default=CACHE, type=Path, help='directory for source ZIP and exchange XLSX reports')
    parser.add_argument('--refresh', action='store_true', help='refresh the Tongdaxin archive')
    args = parser.parse_args()
    if args.start > args.end:
        parser.error('--start must not be after --end')
    days, count, missing, zeros = fetch_chain(args.start, args.end, args.out, args.cache,
                                              args.refresh, write_empty=False)
    if not days:
        parser.error('no settlements in requested dates; output not written')
    print(f'{count} rows across {len(days)} sessions, {days[0]} to {days[-1]}; '
          f'{zeros} zero settlements omitted, {len(missing)} contract files missing.')
    if missing:
        print('Missing contracts:', ', '.join(missing))


if __name__ == '__main__':
    main()
