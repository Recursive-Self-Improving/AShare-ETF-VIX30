"""Local-only reconciliation statistics, per-date details and reference overlays."""
from collections import Counter

from ..references import MARKETS, comparison_rows, error_metrics
from .ledgers import write_etf_charts

DETAIL_FIELDS = ('comparison', 'market', 'trade_date', 'left_pct', 'right_pct',
                 'left_status', 'right_status', 'delta_vol_points')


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
        metrics = error_metrics(left, right, shared)
        print(f'  bias={metrics.bias:+.6f}, MAE={metrics.mae:.6f}, '
              f'RMSE={metrics.rmse:.6f} vol points; '
              f'worst={metrics.worst_day} ({metrics.worst_error:+.6f}); '
              f'exact close matches={metrics.exact}, close nonmatches={n - metrics.exact}')
        if left_name == 'raw' and right_name == 'mirror':
            complete = [day for day in shared if None not in left.quotes[day] and None not in right.quotes[day]]
            matches = sum(left.quotes[day] == right.quotes[day] for day in complete)
            print(f'  complete OHLC overlap={len(complete)}, exact OHLC matches={matches}, '
                  f'OHLC nonmatches={len(complete) - matches}')
    else:
        print('  no paired closes; error metrics unavailable')
    if details is not None:
        for row in comparison_rows(left, right):
            details.writerow((label, market, *row))


def report(sources, details=None):
    pairs = [('estimates', 'raw'), ('estimates', 'mirror'), ('raw', 'mirror')]
    for market in MARKETS:
        for name, source in sources.items():
            if market in source:
                describe(name, market, source[market])
        for a, b in pairs:
            if market in sources[a] and market in sources[b]:
                compare(a, b, market, sources[a][market], sources[b][market], details)


def write_comparison_chart(path, estimates_by_field, published, source):
    market_rows: dict[str, list[dict]] = {}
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
