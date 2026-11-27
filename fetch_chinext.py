#!/usr/bin/env python3
"""Build the SZSE 159915 option chain from Tongdaxin daily settlements and closes.

Sources: https://www.tdx.com.cn/article/alldata.html and SZSE's 合约变更
report (option_hybg, listings tab1 and adjustments tab3). The last float in
each 32-byte option bar is settlement, not the OHLC close at byte offset 16.
"""
import argparse
from bisect import bisect_left, bisect_right
from collections import Counter
import csv
from datetime import date, timedelta
from decimal import Decimal
import gzip
from math import isfinite
import os
from pathlib import Path
import re
from shutil import copyfileobj
import struct
import sys
import tempfile
import time
from urllib.parse import urlencode
from urllib.request import urlopen
from xml.etree import ElementTree as ET
from zipfile import ZipFile


TDX = 'https://www.tdx.com.cn/products/data/data/vipdoc/szqqday.zip'
SZSE = 'https://www.szse.cn/api/report/ShowReport'
LISTED = date(2022, 9, 19)
FIELDS = ('trade_date', 'expiry', 'strike', 'cp', 'settle', 'contract_code', 'close')
SERIES = re.compile(r'159915([CP])([0-9]{4})M([0-9]{6})')
BAR = struct.Struct('<IffffIIf')
CACHE = Path(os.environ.get('XDG_CACHE_HOME', Path.home() / '.cache')) / 'szse-option-159915'


def download(url, path, refresh=False):
    if refresh or not path.is_file():
        with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as stream:
            tmp = Path(stream.name)
        try:
            with urlopen(url, timeout=60) as source, tmp.open('wb') as stream:
                copyfileobj(source, stream)
            with ZipFile(tmp):
                pass
            tmp.replace(path)
        finally:
            tmp.unlink(missing_ok=True)
    return path


def dated_report(tab, end, path):
    query = urlencode(dict(SHOWTYPE='xlsx', CATALOGID='option_hybg', TABKEY=tab,
                           txtKsrq=LISTED.isoformat(), txtZzrq=end.isoformat()))
    return download(f'{SZSE}?{query}', path)


def spreadsheet(path, fields):
    with ZipFile(path) as workbook:
        sheet = ET.fromstring(workbook.read('xl/worksheets/sheet1.xml'))
        shared = ET.fromstring(workbook.read('xl/sharedStrings.xml'))
    strings = [''.join(node.itertext()) for node in shared]

    def cell_value(cell):
        if cell.get('t') == 's':
            return strings[int(cell.findtext('{*}v'))]
        return ''.join(cell.itertext())

    rows = iter(sheet.findall('.//{*}sheetData/{*}row'))
    columns = {cell_value(cell): cell.get('r').rstrip('0123456789') for cell in next(rows)}
    required = {columns[name]: name for name in fields}
    for row in rows:
        yield {required[ref]: cell_value(cell) for cell in row
               if (ref := cell.get('r').rstrip('0123456789')) in required}


def stamp(day):
    return day.year * 10000 + day.month * 100 + day.day


def archive_end(path):
    with ZipFile(path) as archive:
        return max(BAR.unpack_from(data, len(data) - BAR.size)[0]
                   for name in archive.namelist()
                   if (data := archive.read(name)))


def report_end(cache, end):
    # A newer pair is also authoritative for an earlier requested cutoff.
    for path in sorted(cache.glob('listings-????-??-??.xlsx'), reverse=True):
        cutoff = date.fromisoformat(path.stem.removeprefix('listings-'))
        if cutoff >= end and (cache / f'adjustments-{cutoff}.xlsx').is_file():
            return cutoff
    return end


def as_date(day):
    return date(day // 10000, day // 100 % 100, day % 100)


def contracts(cache, start, end):
    adjusted = {}
    cutoff = report_end(cache, end)
    changes = dated_report('tab3', cutoff, cache / f'adjustments-{cutoff}.xlsx')
    for row in spreadsheet(changes, ('合约编码', '标的证券代码', '调整日期')):
        if row['标的证券代码'] != '159915':
            continue
        code = row['合约编码']
        day = stamp(date.fromisoformat(row['调整日期']))
        adjusted[code] = min(day, adjusted.get(code, day))

    listings = dated_report('tab1', cutoff, cache / f'listings-{cutoff}.xlsx')
    fields = ('合约编码', '合约代码', '标的证券代码', '挂牌日期', '到期日',
              '最后交易日', '行权价', '合约单位', '类型', '调整标志')
    result = {}
    for row in spreadsheet(listings, fields):
        match = SERIES.fullmatch(row['合约代码'])
        if (row['标的证券代码'] != '159915' or not match
                or row['合约单位'] != '10000' or row['调整标志'] != '否'):
            continue
        cp, expiry_month, encoded_strike = match.groups()
        expiry = date.fromisoformat(row['到期日'])
        strike = Decimal(row['行权价'])
        code = row['合约编码']
        if (expiry.strftime('%y%m') != expiry_month or strike <= 0
                or strike * 1000 != int(encoded_strike) or row['类型'] != {'C': '认购', 'P': '认沽'}[cp]):
            raise ValueError(f'Inconsistent SZSE contract: {row}')
        first = stamp(max(start, date.fromisoformat(row['挂牌日期'])))
        last = stamp(min(end, expiry, date.fromisoformat(row['最后交易日'])))
        if code in adjusted:
            last = min(last, adjusted[code] - 1)
        if first <= last:
            if code in result:
                raise ValueError(f'Duplicate first listing for SZSE contract {code}')
            result[code] = (first, last, expiry, strike, cp)
    return result


def settlements(archive, metadata):
    rows = []
    days = set()
    missing = []
    zeros = 0
    with ZipFile(archive) as bars:
        names = set(bars.namelist())
        for code, (first, last, expiry, strike, cp) in metadata.items():
            name = f'9#{code}.day'
            if name not in names:
                missing.append(code)
                continue
            previous = 0
            for day, _, _, _, close, _, _, settle in BAR.iter_unpack(bars.read(name)):
                if day <= previous:
                    raise ValueError(f'Non-increasing Tongdaxin dates for {code}: {day}')
                previous = day
                if day > last:
                    break
                if day < first:
                    continue
                days.add(day)
                if not isfinite(settle) or settle < 0:
                    raise ValueError(f'Invalid Tongdaxin settlement for {code} {day}: {settle}')
                if settle == 0:
                    zeros += 1
                    continue
                close_price = f'{close:.4f}' if isfinite(close) and close > 0 else ''
                rows.append((as_date(day), expiry, strike, cp, f'{settle:.4f}', code, close_price))
    return rows, sorted(map(as_date, days)), missing, zeros


def coverage_path(chain_path):
    return chain_path.with_name(chain_path.name.removesuffix('.gz').removesuffix('.csv') + '_coverage.csv')


def write_coverage(chain_path, metadata, days):
    """Count listed standard contracts before expiry, including days with missing bars."""
    stamps = [stamp(day) for day in days]
    listed = Counter()
    for first, last, expiry, _, _ in metadata.values():
        stop = min(bisect_right(stamps, last), bisect_left(days, expiry))
        for day in days[bisect_left(stamps, first):stop]:
            listed[day, expiry] += 1
    with coverage_path(chain_path).open('w', encoding='utf-8', newline='') as f:
        writer = csv.writer(f)
        writer.writerow(('trade_date', 'expiry', 'listed_standard_contracts'))
        writer.writerows((day, expiry, n) for (day, expiry), n in sorted(listed.items()))


def fetch_chain(start, end, out, cache=CACHE, refresh=False, write_empty=True):
    cache.mkdir(parents=True, exist_ok=True)
    path = cache / 'szqqday.zip'
    weekday_end = end - timedelta(days=max(0, end.weekday() - 4))
    if start <= end:
        archive = download(TDX, path, refresh)
        latest = as_date(archive_end(archive))
        if not refresh and latest < weekday_end and time.time() - path.stat().st_mtime >= 1800:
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
        tmp = out.with_suffix(out.suffix + '.tmp')
        try:
            with gzip.open(tmp, 'wt', newline='', encoding='utf-8') as stream:
                writer = csv.writer(stream, lineterminator='\n')
                writer.writerow(FIELDS)
                writer.writerows(rows)
            tmp.replace(out)
        finally:
            tmp.unlink(missing_ok=True)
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
