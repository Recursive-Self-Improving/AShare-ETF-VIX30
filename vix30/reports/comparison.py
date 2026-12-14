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
    message = (f'{label} {market}: valid={counts["valid"]} ({date_range(series.quotes)}), '
               f'missing={counts["missing"]}, invalid={counts["invalid"]}, conflicts={counts["conflict"]}, '
               f'duplicate rows={series.duplicate_rows}, invalid close rows={series.invalid_rows}, '
               f'invalid date rows={series.invalid_dates}')
    if label != 'estimates':
        complete = [q for q in series.quotes.values() if None not in q]
        partial = len(series.quotes) - len(complete)
        envelope = sum(not (low <= min(o, c) <= max(o, c) <= high) for o, high, low, c in complete)
        message += f', partial OHLC={partial}, OHLC envelope anomalies={envelope}'
    print(message)

def compare(left_name, right_name, market, left, right, details):
    label = f'{left_name} vs {right_name}'
    shared = sorted(left.quotes.keys() & right.quotes.keys())
    n = len(shared)
    print(f'{label} {market}: overlap={n} ({date_range(shared)}), '
          f'{left_name}-only valid={len(left.quotes) - n}, {right_name}-only valid={len(right.quotes) - n}')
    if n:
        m = error_metrics(left, right, shared)
        print(f'  bias={m.bias:+.6f}, MAE={m.mae:.6f}, RMSE={m.rmse:.6f} vol points; '
              f'worst={m.worst_day} ({m.worst_error:+.6f}); '
              f'exact close matches={m.exact}, close nonmatches={n - m.exact}')
        if left_name == 'raw' and right_name == 'mirror':
            complete = [d for d in shared if None not in left.quotes[d] + right.quotes[d]]
            matches = sum(left.quotes[d] == right.quotes[d] for d in complete)
            print(f'  complete OHLC overlap={len(complete)}, exact OHLC matches={matches}, '
                  f'OHLC nonmatches={len(complete) - matches}')
    else:
        print('  no paired closes; error metrics unavailable')
    if details is not None:
        for row in comparison_rows(left, right):
            details.writerow((label, market, *row))

def report(sources, details=None):
    for market in MARKETS:
        available = {name: data[market] for name, data in sources.items() if market in data}
        for name, series in available.items():
            describe(name, market, series)
        for a, b in (('estimates', 'raw'), ('estimates', 'mirror'), ('raw', 'mirror')):
            if a in available and b in available:
                compare(a, b, market, available[a], available[b], details)

def write_comparison_chart(path, estimates_by_field, published, source):
    market_rows = {}
    for market in MARKETS:
        inputs = {field: tables[market] for field, tables in estimates_by_field.items()}
        if market in published: inputs['forum_close_pct'] = published[market]
        # Trim empty dates around a market's history, preserving interior gaps.
        observed = set().union(*(s.quotes for s in inputs.values()))
        start, end = min(observed, default=''), max(observed, default='')
        dates = sorted(set().union(*(s.status for s in inputs.values())))
        market_rows[market] = [dict(trade_date=d, **{key: s.close(d) for key, s in inputs.items()})
                               for d in dates if start <= d <= end]
    write_etf_charts(path, market_rows, source)
