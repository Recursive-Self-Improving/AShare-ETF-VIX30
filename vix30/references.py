"""Local comparison inputs. Published values never enter a volatility calculation."""
import csv, io, math
from collections import namedtuple
from dataclasses import dataclass, field
from datetime import date, datetime

RAW_URL = 'http://1.optbbs.com/d/csv/d/k.csv'
MIRROR_REVISION = '2edfb348e99ac9f15faa398ea4548a3eeb9faa05'
MIRROR_URL = ('https://raw.githubusercontent.com/Recursive-Self-Improving/AKShare-index_qvix_scope/'
              f'{MIRROR_REVISION}/data/current/qvix-group')
MARKETS = {'510050': (1, 'qvix_50etf'), '159915': (71, 'qvix_cyb'), '588000': (83, 'qvix_kcb')}
OHLC = ('open', 'high', 'low', 'close')
ErrorMetrics = namedtuple('ErrorMetrics', 'bias mae rmse worst_day worst_error exact')

def positive_number(value):
    try: number = float(value)
    except ValueError: return None
    return number if 0 < number < math.inf else None

@dataclass
class Series:
    quotes: dict = field(default_factory=dict)
    status: dict = field(default_factory=dict)
    duplicate_rows: int = 0
    invalid_rows: int = 0
    invalid_dates: int = 0

    def add(self, day, cells, *, conflict=False):
        cells = tuple(cell.strip() for cell in cells)
        quote = tuple(map(positive_number, cells))
        previous = self.status.get(day)
        self.duplicate_rows += previous is not None
        self.invalid_rows += bool(cells[-1]) and quote[-1] is None
        # A bad open, high or low alone cannot invalidate a published close.
        different = previous == 'valid' and quote[-1] is not None and self.quotes[day] != quote
        if conflict or previous == 'conflict' or different:
            self.status[day] = 'conflict'
            self.quotes.pop(day, None)
        elif quote[-1] is not None:
            self.quotes[day], self.status[day] = quote, 'valid'
        elif previous not in ('valid', 'invalid'):
            self.status[day] = 'invalid' if cells[-1] else 'missing'

    def close(self, day):
        return self.quotes.get(day, (None,))[-1]

def iso_day(value):
    value = value.strip()
    if date.fromisoformat(value).isoformat() != value: raise ValueError('expected YYYY-MM-DD')
    return value

def csv_rows(text, required):
    rows = csv.DictReader(io.StringIO(text, newline=''), restval='', strict=True)
    bad = [name for name in required if (rows.fieldnames or []).count(name) != 1]
    if bad: raise ValueError('expected one of each CSV column: ' + ', '.join(bad))
    return rows

def _dated(rows, column, series):
    for row in rows:
        try:
            value = row[column].strip()
            day = datetime.strptime(value, '%Y/%m/%d').date().isoformat() if column == 0 else iso_day(value)
        except ValueError:
            for item in series: item.invalid_dates += 1
        else:
            yield day, row

def load_estimates(text, fields):
    result = {field: {m: Series() for m in MARKETS} for field in fields}
    columns = {f'{m}_{f}': s for f, markets in result.items() for m, s in markets.items()}
    for day, row in _dated(csv_rows(text, ('trade_date', *columns)), 'trade_date', columns.values()):
        for col, series in columns.items():
            series.add(day, (row[col],))
    return result

def load_raw(text):
    series = {market: Series() for market in MARKETS}
    rows = csv.reader(io.StringIO(text, newline=''), strict=True)
    data = (r for i, r in enumerate(rows) if r and (i or r[:2] != ['', '2']))
    for day, row in _dated(data, 0, series.values()):
        for market, (start, _) in MARKETS.items():
            cells = row[start:start + 4]
            series[market].add(day, cells + [''] * (4 - len(cells)))
    if not any(item.status for item in series.values()): raise ValueError('no dated Optbbs rows')
    return series

def load_mirror(text):
    series = Series()
    for day, row in _dated(csv_rows(text, ('date', *OHLC, 'quality')), 'date', [series]):
        series.add(day, (row[key] for key in OHLC), conflict=row['quality'].strip() == 'conflict')
    if not series.status: raise ValueError('no dated mirror rows')
    return series

def error_metrics(left, right, shared):
    errors = [left.close(day) - right.close(day) for day in shared]
    n = len(errors)
    scale = math.sqrt(n)
    worst = max(range(n), key=lambda i: abs(errors[i]))
    return ErrorMetrics(math.fsum(e / n for e in errors), math.fsum(abs(e) / n for e in errors),
                        math.hypot(*(e / scale for e in errors)), shared[worst], errors[worst], errors.count(0))

def comparison_rows(left, right):
    for day in sorted(left.status.keys() | right.status.keys()):
        a, b = left.close(day), right.close(day)
        yield (day, a, b, left.status.get(day, 'absent'), right.status.get(day, 'absent'),
               None if a is None or b is None else a - b)
