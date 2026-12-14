#!/usr/bin/env python3
"""Compare independently calculated ETF QVIX estimates with published closes."""
import argparse, csv, sys
from pathlib import Path
from urllib.request import urlopen
from vix30.markets import COMPARISON_CSV, ETF_READINGS
from vix30.references import (MARKETS, MIRROR_REVISION, MIRROR_URL, OHLC, RAW_URL, Series, csv_rows, iso_day,
                              load_estimates, load_mirror, load_raw, positive_number)
from vix30.reports.comparison import DETAIL_FIELDS, compare, date_range, describe, report, write_comparison_chart
from vix30.reports.ledgers import write_etf_charts

__all__ = ['MARKETS', 'MIRROR_REVISION', 'MIRROR_URL', 'OHLC', 'RAW_URL', 'Series', 'arguments', 'compare', 'csv_rows',
           'date_range', 'describe', 'iso_day', 'load_estimates', 'load_mirror', 'load_raw', 'main', 'positive_number',
           'read_url', 'write_comparison_chart', 'write_etf_charts']

def read_url(url, encoding):
    with urlopen(url, timeout=15) as response:
        return response.read().decode(encoding)

def arguments(argv):
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--estimates', type=Path, default=Path(COMPARISON_CSV),
                   help='local combined estimate CSV (default: %(default)s)')
    p.add_argument('--reference', choices=('both', 'raw', 'mirror'), default='both',
                   help='published feed(s) to compare (default: %(default)s)')
    p.add_argument('--raw-file', type=Path, help='read a saved Optbbs GBK CSV instead of HTTP')
    p.add_argument('--mirror-dir', type=Path, help='read qvix_*/observations.csv under this local directory')
    p.add_argument('--offline', action='store_true', help='never fetch a missing local input')
    p.add_argument('--references-only', action='store_true', help='check source agreement without estimates')
    p.add_argument('--details', type=Path, help='create a new local per-date comparison CSV')
    p.add_argument('--chart', type=Path, help='create three local charts: old and new estimates vs published closes')
    args = p.parse_args(argv)
    if args.chart:
        if args.references_only: p.error('--chart requires estimates')
        if args.details and args.chart.resolve() == args.details.resolve():
            p.error('--chart and --details require distinct paths')
        if args.chart.exists(): p.error(f'chart already exists: {args.chart}')
    if args.references_only and args.reference != 'both':
        p.error('--references-only requires --reference both')
    if args.offline and ((args.reference != 'mirror' and not args.raw_file) or
                         (args.reference != 'raw' and not args.mirror_dir)):
        p.error('--offline requires local paths for each selected reference')
    return args

def _load(source, label, parse, encoding='utf-8-sig'):
    try:
        text = source.read_text(encoding=encoding) if isinstance(source, Path) else read_url(source, encoding)
        return parse(text)
    except (OSError, ValueError, csv.Error) as error:
        print(f'{label} unavailable ({source}): {error}', file=sys.stderr)

def _read_references(args):
    raw, mirror = {}, {}
    if args.reference != 'mirror':
        source = args.raw_file or RAW_URL
        raw = _load(source, 'raw', load_raw, 'gbk') or {}
        if raw: print(f'Optbbs raw: {source}')
    if args.reference != 'raw':
        print(f'AKShare mirror: {args.mirror_dir or MIRROR_URL}')
        for market, (_, directory) in MARKETS.items():
            name = f'{directory}/observations.csv'
            source = args.mirror_dir / name if args.mirror_dir else f'{MIRROR_URL}/{name}'
            if series := _load(source, f'mirror {market}', load_mirror):
                mirror[market] = series
    return raw, mirror

def main(argv=None):
    args = arguments(argv)
    estimates = {}
    if not args.references_only:
        fields = ETF_READINGS if args.chart else ('qvix_estimate_pct',)
        estimates = _load(args.estimates, 'estimates', lambda text: load_estimates(text, fields))
        if estimates is None: return 1
    raw, mirror = _read_references(args)
    if not (raw or mirror) or (args.references_only and not (raw and mirror)): return 1
    print('Optbbs and the AKShare mirror share one underlying feed, not independent market truth.')
    print('Bias and signed errors are left minus right. No missing values are filled.')
    sources = dict(estimates=estimates.get('qvix_estimate_pct', {}), raw=raw, mirror=mirror)
    try:
        output, path = 'details', args.details
        if args.details:
            with args.details.open('x', encoding='utf-8', newline='') as stream:
                details = csv.writer(stream)
                details.writerow(DETAIL_FIELDS)
                report(sources, details)
        else:
            report(sources)
        if args.chart:
            output, path = 'chart', args.chart
            published, label = (raw, 'OptBBS k.csv') if raw else (mirror, 'AKShare 同源快照')
            write_comparison_chart(args.chart, estimates, published, label)
            print(f'Local comparison chart: {args.chart} ({label})')
    except OSError as error:
        print(f'{output} unavailable ({path}): {error}', file=sys.stderr)
        return 1
    return 0

if __name__ == '__main__': sys.exit(main())
