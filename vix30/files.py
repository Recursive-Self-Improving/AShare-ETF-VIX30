"""CSV, gzip and atomic file replacement for downloads, ledgers and reports."""
from __future__ import annotations
import csv, gzip, heapq, io
from collections import Counter
from contextlib import contextmanager, ExitStack
from datetime import date
from pathlib import Path
from tempfile import NamedTemporaryFile
from typing import TextIO
from .markets import CHAIN_FIELDS

@contextmanager
def temporary_output(path):
    with NamedTemporaryFile(dir=path.parent, delete=False) as stream:
        tmp = Path(stream.name)
    try:
        yield tmp
        tmp.replace(path)
    finally:
        tmp.unlink(missing_ok=True)

def open_slice(path: Path) -> TextIO:
    opener = gzip.open if path.suffix == '.gz' else open
    return opener(path, 'rt', encoding='utf-8-sig')

@contextmanager
def slice_writer(path, *, compressed):
    # Neither a temporary name nor a timestamp should enter the gzip header.
    with temporary_output(path) as tmp, tmp.open('wb') as raw:
        out = gzip.GzipFile(filename='', fileobj=raw, mode='wb', mtime=0) if compressed else raw
        with io.TextIOWrapper(out, encoding='utf-8', newline='') as stream:
            yield stream

def write_chain_csv(path, rows, *, fields=CHAIN_FIELDS, compressed=True):
    with slice_writer(path, compressed=compressed) as stream:
        writer = csv.writer(stream, lineterminator='\n' if compressed else '\r\n')
        writer.writerow(fields)
        writer.writerows(rows)

def write_csv(path, fields, rows):
    with path.open('w', encoding='utf-8-sig', newline='') as stream:
        writer = csv.DictWriter(stream, fields)
        writer.writeheader()
        writer.writerows(rows)

def write_daily(path, fields, rows, unit):
    write_csv(path, fields, rows)
    counts = dict(Counter(r['status'] for r in rows))
    print(f'{path}: {rows[0]["trade_date"]} .. {rows[-1]["trade_date"]} | {len(rows)} {unit}{counts}')

def records(path):
    with path.open(encoding='utf-8-sig', newline='') as stream:
        yield from csv.DictReader(stream)

def sessions(path: Path, start: date | None, end: date | None) -> dict[date, float | None]:
    result = {}
    for row in records(path):
        day = date.fromisoformat(row['trade_date'])
        if (start or date.min) <= day <= (end or date.max):
            if day in result: raise ValueError(f'参考交易日重复: {day}')
            rate = row['shibor_1m_pct'].strip()
            result[day] = float(rate) if rate else None
    return result

def load_ledger(path: Path) -> dict[str, dict[str, str]]:
    table = {}
    if not path.exists(): return table
    for row in records(path):
        day = row['trade_date']
        if day in table: raise ValueError(f'{path}: 重复交易日 {day}')
        table[day] = row
    return table

def text_record(fields, row):
    return {k: str(row[k]) if row.get(k) is not None else '' for k in fields}

def write_ledger(path, fields, table):
    write_csv(path, fields, (table[d] for d in sorted(table)))

def merge_slice(old_path, new_path, output, days, *, check_counts):
    """Merge sorted ISO-dated lines, replacing complete accepted sessions only."""
    counts = Counter()
    def selected(stream, path, fresh):
        previous = ''
        for line in stream:
            day = line[:10]
            if day < previous: raise ValueError(f'{path}: 行情未按交易日排序 {day}')
            previous = day
            if (day in days) == fresh:
                if fresh: counts[day] += 1
                yield line

    with ExitStack() as stack:
        new = stack.enter_context(open_slice(new_path))
        header = new.readline()
        if not header.startswith('trade_date,'): raise ValueError(f'{new_path}: 无效的行情表头')
        old = stack.enter_context(open_slice(old_path)) if old_path.is_file() else ()
        if old and old.readline() != header: raise ValueError(f'{new_path}: 行情表头与历史不一致')
        with slice_writer(output, compressed=output.suffix == '.gz') as stream:
            stream.write(header)
            retained, fresh = selected(old, old_path, False), selected(new, new_path, True)
            stream.writelines(heapq.merge(retained, fresh, key=lambda line: line[:10]))
            if check_counts and counts != days: raise ValueError(f'{new_path}: 合约行数与逐日统计不一致')
