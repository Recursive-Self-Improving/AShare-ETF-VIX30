#!/usr/bin/env python3
"""Compare independently calculated ETF QVIX estimates with published closes."""

import argparse
import csv
import io
import math
import sys
from collections import Counter
from dataclasses import dataclass, field
from datetime import date, datetime
from pathlib import Path
from urllib.request import urlopen

from vix_reports import write_etf_charts


RAW_URL = 'http://1.optbbs.com/d/csv/d/k.csv'
MIRROR_REVISION = '2edfb348e99ac9f15faa398ea4548a3eeb9faa05'
MIRROR_URL = (
    'https://raw.githubusercontent.com/Recursive-Self-Improving/AKShare-index_qvix_scope/'
    f'{MIRROR_REVISION}/data/current/qvix-group'
)
MARKETS = {'510050': (1, 'qvix_50etf'), '159915': (71, 'qvix_cyb'), '588000': (83, 'qvix_kcb')}
OHLC = ('open', 'high', 'low', 'close')


def positive_number(value):
    try:
        number = float(value)
    except ValueError:
        return None
    return number if math.isfinite(number) and number > 0 else None


@dataclass
class Series:
    # An incomplete or inconsistent O/H/L does not invalidate a published close.
    quotes: dict = field(default_factory=dict)
    status: dict = field(default_factory=dict)
    duplicate_rows: int = 0
    invalid_rows: int = 0
    invalid_dates: int = 0

    def add(self, day, cells, *, conflict=False):
        cells = tuple(cell.strip() for cell in cells)
        quote = tuple(map(positive_number, cells))
        previous = self.status.get(day)
        if previous is not None:
            self.duplicate_rows += 1
        if cells[-1] and quote[-1] is None:
            self.invalid_rows += 1
        if (conflict or previous == 'conflict' or
                (quote[-1] is not None and previous == 'valid' and self.quotes[day] != quote)):
            self.status[day] = 'conflict'
            self.quotes.pop(day, None)
        elif quote[-1] is not None:
            self.quotes[day] = quote
            self.status[day] = 'valid'
        elif previous not in ('valid', 'invalid'):
            self.status[day] = 'invalid' if cells[-1] else 'missing'

    def close(self, day):
        quote = self.quotes.get(day)
        return quote[-1] if quote is not None else None


def iso_day(value):
    value = value.strip()
    if date.fromisoformat(value).isoformat() != value:
        raise ValueError('expected YYYY-MM-DD')
    return value


def csv_rows(text, required):
    rows = csv.DictReader(io.StringIO(text, newline=''), restval='', strict=True)
    columns = rows.fieldnames or []
    bad = [name for name in required if columns.count(name) != 1]
    if bad:
        raise ValueError('expected one of each CSV column: ' + ', '.join(bad))
    return rows


def load_estimates(text, fields):
    by_field = {field: {market: Series() for market in MARKETS} for field in fields}
    columns = {f'{market}_{field}': series for field, markets in by_field.items()
               for market, series in markets.items()}
    for row in csv_rows(text, ('trade_date', *columns)):
        try:
            day = iso_day(row['trade_date'])
        except ValueError:
            for series in columns.values():
                series.invalid_dates += 1
            continue
        for col, series in columns.items():
            series.add(day, (row[col],))
    return by_field


def load_raw(text):
    series = {market: Series() for market in MARKETS}
    rows = csv.reader(io.StringIO(text, newline=''), strict=True)
    for index, row in enumerate(rows):
        if not row or (index == 0 and row[:2] == ['', '2']):
            continue  # Optbbs has a positional numbered header, not named OHLC.
        try:
            day = datetime.strptime(row[0].strip(), '%Y/%m/%d').date().isoformat()
        except ValueError:
            for market in series.values():
                market.invalid_dates += 1
            continue
        for market, (start, _) in MARKETS.items():
            cells = row[start:start + 4]
            series[market].add(day, cells + [''] * (4 - len(cells)))
    if not any(item.status for item in series.values()):
        raise ValueError('no dated Optbbs rows')
    return series


def load_mirror(text):
    series = Series()
    for row in csv_rows(text, ('date', *OHLC, 'quality')):
        try:
            day = iso_day(row['date'])
        except ValueError:
            series.invalid_dates += 1
            continue
        series.add(day, (row[key] for key in OHLC), conflict=row['quality'].strip() == 'conflict')
    if not series.status:
        raise ValueError('no dated mirror rows')
    return series


def read_url(url, encoding):
    with urlopen(url, timeout=15) as response:
        return response.read().decode(encoding)


def date_range(days):
    return f'{min(days)}..{max(days)}' if days else 'n/a'


def describe(label, market, series):
    counts = Counter(series.status.values())
    partial = envelope = 0
    if label != 'estimates':
        for open_, high, low, close in series.quotes.values():
            if open_ is None or high is None or low is None:
                partial += 1
            elif not (low <= min(open_, close) <= max(open_, close) <= high):
                envelope += 1
    message = (f'{label} {market}: valid={counts["valid"]} ({date_range(series.quotes)}), '
               f'missing={counts["missing"]}, invalid={counts["invalid"]}, conflicts={counts["conflict"]}, '
               f'duplicate rows={series.duplicate_rows}, invalid close rows={series.invalid_rows}, '
               f'invalid date rows={series.invalid_dates}')
    if label != 'estimates':
        message += f', partial OHLC={partial}, OHLC envelope anomalies={envelope}'
    print(message)


def compare(left_name, right_name, market, left, right, details):
    label = f'{left_name} vs {right_name}'
    shared = sorted(left.quotes.keys() & right.quotes.keys())
    n = len(shared)
    print(f'{label} {market}: overlap={n} ({date_range(shared)}), '
          f'{left_name}-only valid={len(left.quotes) - n}, {right_name}-only valid={len(right.quotes) - n}')
    if n:
        errors = [left.close(day) - right.close(day) for day in shared]
        scale = math.sqrt(n)
        worst = max(range(n), key=lambda i: abs(errors[i]))
        print(f'  bias={math.fsum(error / n for error in errors):+.6f}, '
              f'MAE={math.fsum(abs(error) / n for error in errors):.6f}, '
              f'RMSE={math.hypot(*(error / scale for error in errors)):.6f} vol points; '
              f'worst={shared[worst]} ({errors[worst]:+.6f}); '
              f'exact close matches={errors.count(0)}, close nonmatches={n - errors.count(0)}')
        if left_name == 'raw' and right_name == 'mirror':
            complete = [day for day in shared if None not in left.quotes[day] and None not in right.quotes[day]]
            matches = sum(left.quotes[day] == right.quotes[day] for day in complete)
            print(f'  complete OHLC overlap={len(complete)}, exact OHLC matches={matches}, '
                  f'OHLC nonmatches={len(complete) - matches}')
    else:
        print('  no paired closes; error metrics unavailable')
    if details is not None:
        for day in sorted(left.status.keys() | right.status.keys()):
            a, b = left.close(day), right.close(day)
            details.writerow((label, market, day, a, b, left.status.get(day, 'absent'),
                              right.status.get(day, 'absent'), None if a is None or b is None else a - b))


def write_comparison_chart(path, estimates_by_field, published, source):
    market_rows = {}
    for market in MARKETS:
        inputs = {field: tables[market] for field, tables in estimates_by_field.items()}
        if market in published:
            inputs['forum_close_pct'] = published[market]
        # Wide CSVs contain empty columns before the younger ETFs exist. Keep all interior gaps.
        observed = set().union(*(s.quotes for s in inputs.values()))
        if not observed:
            market_rows[market] = []
            continue
        start, end = min(observed), max(observed)
        dates = sorted(set().union(*(s.status for s in inputs.values())))
        market_rows[market] = [dict(trade_date=d, **{key: s.close(d) for key, s in inputs.items()})
                               for d in dates if start <= d <= end]
    write_etf_charts(path, market_rows, source)


def arguments(argv):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--estimates', type=Path, default=Path('three_markets_vix30.csv'),
                        help='local combined estimate CSV (default: %(default)s)')
    parser.add_argument('--reference', choices=('both', 'raw', 'mirror'), default='both',
                        help='published feed(s) to compare (default: %(default)s)')
    parser.add_argument('--raw-file', type=Path, help='read a saved Optbbs GBK CSV instead of HTTP')
    parser.add_argument('--mirror-dir', type=Path, help='read qvix_*/observations.csv under this local directory')
    parser.add_argument('--offline', action='store_true', help='never fetch a missing local input')
    parser.add_argument('--references-only', action='store_true', help='check source agreement without estimates')
    parser.add_argument('--details', type=Path, help='create a new local per-date comparison CSV')
    parser.add_argument('--chart', type=Path, help='create three local charts: old and new estimates vs published closes')
    args = parser.parse_args(argv)
    if args.chart and args.references_only:
        parser.error('--chart requires estimates')
    if args.chart and args.details and args.chart.resolve() == args.details.resolve():
        parser.error('--chart and --details require distinct paths')
    if args.chart and args.chart.exists():
        parser.error(f'chart already exists: {args.chart}')
    if args.references_only and args.reference != 'both':
        parser.error('--references-only requires --reference both')
    if args.offline and ((args.reference != 'mirror' and args.raw_file is None) or
                         (args.reference != 'raw' and args.mirror_dir is None)):
        parser.error('--offline requires local paths for each selected reference')
    return args


def main(argv=None):
    args = arguments(argv)
    estimates = {}
    if not args.references_only:
        try:
            fields = ('qvix_estimate_pct', 'legacy_vix30_pct') if args.chart else ('qvix_estimate_pct',)
            estimates_by_field = load_estimates(args.estimates.read_text(encoding='utf-8-sig'), fields)
            estimates = estimates_by_field['qvix_estimate_pct']
        except (OSError, ValueError, csv.Error) as error:
            print(f'estimates unavailable ({args.estimates}): {error}', file=sys.stderr)
            return 1

    raw, mirror = {}, {}
    if args.reference != 'mirror':
        source = args.raw_file or RAW_URL
        try:
            raw = load_raw(args.raw_file.read_text(encoding='gbk') if args.raw_file else read_url(RAW_URL, 'gbk'))
            print(f'Optbbs raw: {source}')
        except (OSError, ValueError, csv.Error) as error:
            print(f'raw unavailable ({source}): {error}', file=sys.stderr)
    if args.reference != 'raw':
        print(f'AKShare mirror: {args.mirror_dir or MIRROR_URL}')
        for market, (_, directory) in MARKETS.items():
            name = f'{directory}/observations.csv'
            source = args.mirror_dir / name if args.mirror_dir else f'{MIRROR_URL}/{name}'
            try:
                text = source.read_text(encoding='utf-8-sig') if args.mirror_dir else read_url(source, 'utf-8-sig')
                mirror[market] = load_mirror(text)
            except (OSError, ValueError, csv.Error) as error:
                print(f'mirror {market} unavailable ({source}): {error}', file=sys.stderr)
    if not (raw or mirror) or (args.references_only and not (raw and mirror)):
        return 1

    print('Optbbs and the AKShare mirror share one underlying feed, not independent market truth.')
    print('Bias and signed errors are left minus right. No missing values are filled.')
    sources = {'estimates': estimates, 'raw': raw, 'mirror': mirror}
    pairs = [('estimates', 'raw'), ('estimates', 'mirror'), ('raw', 'mirror')]

    def report(details=None):
        for market in MARKETS:
            for name, source in sources.items():
                if market in source:
                    describe(name, market, source[market])
            for a, b in pairs:
                if market in sources[a] and market in sources[b]:
                    compare(a, b, market, sources[a][market], sources[b][market], details)

    if args.details is None:
        report()
    else:
        try:
            with args.details.open('x', encoding='utf-8', newline='') as stream:
                details = csv.writer(stream)
                details.writerow(('comparison', 'market', 'trade_date', 'left_pct', 'right_pct',
                                  'left_status', 'right_status', 'delta_vol_points'))
                report(details)
        except OSError as error:
            print(f'details unavailable ({args.details}): {error}', file=sys.stderr)
            return 1
    if args.chart:
        published, label = (raw, 'OptBBS k.csv') if raw else (mirror, 'AKShare 同源快照')
        try:
            write_comparison_chart(args.chart, estimates_by_field, published, label)
        except OSError as error:
            print(f'chart unavailable ({args.chart}): {error}', file=sys.stderr)
            return 1
        print(f'Local comparison chart: {args.chart} ({label})')
    return 0


if __name__ == '__main__':
    sys.exit(main())
