"""Local comparison inputs and metrics. No published value enters a volatility calculation."""
import csv
import io
import math
from dataclasses import dataclass, field
from datetime import date, datetime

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
            for item in series.values():
                item.invalid_dates += 1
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


@dataclass(frozen=True)
class ErrorMetrics:
    bias: float
    mae: float
    rmse: float
    worst_day: str
    worst_error: float
    exact: int


def error_metrics(left: Series, right: Series, shared: list[str]) -> ErrorMetrics:
    """Compare only valid paired closes, in date order. Ties use the earliest day."""
    errors = [left.close(day) - right.close(day) for day in shared]
    n = len(errors)
    scale = math.sqrt(n)
    worst = max(range(n), key=lambda i: abs(errors[i]))
    return ErrorMetrics(
        bias=math.fsum(error / n for error in errors),
        mae=math.fsum(abs(error) / n for error in errors),
        rmse=math.hypot(*(error / scale for error in errors)),
        worst_day=shared[worst],
        worst_error=errors[worst],
        exact=errors.count(0),
    )


def comparison_rows(left: Series, right: Series):
    """Union for the detailed audit. Preserve absent, missing, invalid and conflict states."""
    for day in sorted(left.status.keys() | right.status.keys()):
        a, b = left.close(day), right.close(day)
        yield (day, a, b, left.status.get(day, 'absent'), right.status.get(day, 'absent'),
               None if a is None or b is None else a - b)
