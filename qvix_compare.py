#!/usr/bin/env python3
"""Compare independently calculated ETF QVIX estimates with published closes."""

import argparse
import csv
import sys
from pathlib import Path
from urllib.request import urlopen

from vix30.markets import COMPARISON_CSV, ETF_READINGS
from vix30.references import (
    MARKETS,
    MIRROR_REVISION,
    MIRROR_URL,
    OHLC,
    RAW_URL,
    Series,
    csv_rows,
    iso_day,
    load_estimates,
    load_mirror,
    load_raw,
    positive_number,
)
from vix30.reports.comparison import (
    DETAIL_FIELDS,
    compare,
    date_range,
    describe,
    report,
    write_comparison_chart,
)
from vix30.reports.ledgers import write_etf_charts

__all__ = [
    'MARKETS', 'MIRROR_REVISION', 'MIRROR_URL', 'OHLC', 'RAW_URL', 'Series', 'arguments', 'compare', 'csv_rows',
    'date_range', 'describe', 'iso_day', 'load_estimates', 'load_mirror', 'load_raw', 'main', 'positive_number',
    'read_url', 'write_comparison_chart', 'write_etf_charts',
]


def read_url(url, encoding):
    with urlopen(url, timeout=15) as response:
        return response.read().decode(encoding)


def arguments(argv):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--estimates', type=Path, default=Path(COMPARISON_CSV),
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


def _read_references(args):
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
                text = source.read_text(encoding='utf-8-sig') if isinstance(source, Path) else read_url(source, 'utf-8-sig')
                mirror[market] = load_mirror(text)
            except (OSError, ValueError, csv.Error) as error:
                print(f'mirror {market} unavailable ({source}): {error}', file=sys.stderr)
    return raw, mirror


def main(argv=None):
    args = arguments(argv)
    estimates = {}
    if not args.references_only:
        try:
            fields = ETF_READINGS if args.chart else ('qvix_estimate_pct',)
            estimates_by_field = load_estimates(args.estimates.read_text(encoding='utf-8-sig'), fields)
            estimates = estimates_by_field['qvix_estimate_pct']
        except (OSError, ValueError, csv.Error) as error:
            print(f'estimates unavailable ({args.estimates}): {error}', file=sys.stderr)
            return 1

    raw, mirror = _read_references(args)
    if not (raw or mirror) or (args.references_only and not (raw and mirror)):
        return 1

    print('Optbbs and the AKShare mirror share one underlying feed, not independent market truth.')
    print('Bias and signed errors are left minus right. No missing values are filled.')
    sources = {'estimates': estimates, 'raw': raw, 'mirror': mirror}

    if args.details is None:
        report(sources)
    else:
        try:
            with args.details.open('x', encoding='utf-8', newline='') as stream:
                details = csv.writer(stream)
                details.writerow(DETAIL_FIELDS)
                report(sources, details)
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
