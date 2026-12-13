"""SZSE contract listings, adjustment intervals and standard-strip coverage."""
import csv
import re
from bisect import bisect_left, bisect_right
from collections import Counter
from datetime import date
from decimal import Decimal, InvalidOperation
from math import isfinite
from xml.etree import ElementTree as ET
from zipfile import ZipFile

from ..files import temporary_output
from ..markets import COVERAGE_FIELDS, coverage_path
from .tdx import BAR, as_date, close_price, prices, stamp

SERIES = re.compile(r'159915([CP])([0-9]{4})M([0-9]{6})')
ADJUSTMENT_FIELDS = ('合约编码', '标的证券代码', '调整日期')
LISTING_FIELDS = ('合约编码', '合约代码', '标的证券代码', '挂牌日期', '到期日',
                  '最后交易日', '行权价', '合约单位', '类型', '调整标志')


def spreadsheet(path, fields):
    """Read the named columns of a SZSE XLSX, including sparse cells and shared strings."""
    with ZipFile(path) as workbook:
        try:
            sheet = ET.fromstring(workbook.read('xl/worksheets/sheet1.xml'))
            shared = ET.fromstring(workbook.read('xl/sharedStrings.xml'))
        except ET.ParseError as exc:
            raise ValueError(f'Invalid SZSE spreadsheet XML: {path}') from exc
    strings = [''.join(node.itertext()) for node in shared]

    def cell_value(cell):
        if cell.get('t') == 's':
            index = int(cell.findtext('{*}v', default=''))
            if not 0 <= index < len(strings):
                raise ValueError(f'Invalid SZSE string reference in {path}: {index}')
            return strings[index]
        return ''.join(cell.itertext())

    def column(cell):
        return cell.attrib['r'].rstrip('0123456789')

    rows = iter(sheet.findall('.//{*}sheetData/{*}row'))
    header = next(rows, None)
    if header is None:
        raise ValueError(f'Empty SZSE spreadsheet: {path}')
    columns = {cell_value(cell): column(cell) for cell in header}
    required = {columns[name]: name for name in fields}
    for row in rows:
        yield {required[ref]: cell_value(cell) for cell in row if (ref := column(cell)) in required}


def archive_end(path):
    latest = 0
    with ZipFile(path) as archive:
        for name in archive.namelist():
            data = archive.read(name)
            if not data:
                continue
            if len(data) % BAR.size:
                raise ValueError(f'Truncated Tongdaxin option data: {name}')
            latest = max(latest, BAR.unpack_from(data, len(data) - BAR.size)[0])
    if not latest:
        raise ValueError(f'Empty Tongdaxin archive: {path}')
    return latest


def report_end(cache, end):
    # A newer pair is also authoritative for an earlier requested cutoff.
    for path in sorted(cache.glob('listings-????-??-??.xlsx'), reverse=True):
        cutoff = date.fromisoformat(path.stem.removeprefix('listings-'))
        if cutoff >= end and (cache / f'adjustments-{cutoff}.xlsx').is_file():
            return cutoff
    return end


def standard_contracts(changes, listings, start, end):
    """Use each standard contract up to, but excluding, its first adjustment day."""
    adjusted: dict[str, int] = {}
    for row in changes:
        if row['标的证券代码'] != '159915':
            continue
        code = row['合约编码']
        day = stamp(date.fromisoformat(row['调整日期']))
        adjusted[code] = min(day, adjusted.get(code, day))

    result = {}
    for row in listings:
        match = SERIES.fullmatch(row['合约代码'])
        if (row['标的证券代码'] != '159915' or not match
                or row['合约单位'] != '10000' or row['调整标志'] != '否'):
            continue
        cp, expiry_month, encoded_strike = match.groups()
        expiry = date.fromisoformat(row['到期日'])
        try:
            strike = Decimal(row['行权价'])
        except InvalidOperation as exc:
            raise ValueError(f'Invalid SZSE strike: {row}') from exc
        code = row['合约编码']
        if (expiry.strftime('%y%m') != expiry_month or not strike.is_finite() or strike <= 0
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
            for day, close, settle in prices(bars.read(name)):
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
                rows.append((as_date(day), expiry, strike, cp, f'{settle:.4f}', code, close_price(close)))
    return rows, sorted(map(as_date, days)), missing, zeros


def write_coverage(chain_path, metadata, days):
    """Count listed standard contracts before expiry, including days with missing bars."""
    stamps = [stamp(day) for day in days]
    listed: Counter[tuple[date, date]] = Counter()
    for first, last, expiry, _, _ in metadata.values():
        stop = min(bisect_right(stamps, last), bisect_left(days, expiry))
        for day in days[bisect_left(stamps, first):stop]:
            listed[day, expiry] += 1
    with temporary_output(coverage_path(chain_path)) as tmp, tmp.open('w', encoding='utf-8', newline='') as f:
        writer = csv.writer(f)
        writer.writerow(COVERAGE_FIELDS)
        writer.writerows((day, expiry, n) for (day, expiry), n in sorted(listed.items()))
