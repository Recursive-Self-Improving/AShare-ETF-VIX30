"""CSV and gzip boundaries shared by downloads, updates and reports."""
from __future__ import annotations

import csv
import gzip
import heapq
import io
from collections import Counter
from collections.abc import Iterable, Iterator, Mapping
from contextlib import ExitStack, contextmanager
from datetime import date
from pathlib import Path
from tempfile import NamedTemporaryFile
from typing import TextIO

from .markets import CHAIN_FIELDS


@contextmanager
def temporary_output(path: Path) -> Iterator[Path]:
    """Only replace a cached or user-facing file once its complete contents validate."""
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
def slice_writer(path: Path, *, compressed: bool) -> Iterator[TextIO]:
    """Stable bytes for repeated updates, independent of temporary paths or wall time."""
    if not compressed:
        with path.open('w', encoding='utf-8', newline='') as stream:
            yield stream
        return
    with path.open('wb') as raw:
        with gzip.GzipFile(filename='', fileobj=raw, mode='wb', mtime=0) as binary:
            with io.TextIOWrapper(binary, encoding='utf-8', newline='') as stream:
                yield stream


def write_chain_csv(path: Path, rows: Iterable[tuple]) -> None:
    with temporary_output(path) as tmp, slice_writer(tmp, compressed=True) as stream:
        writer = csv.writer(stream, lineterminator='\n')
        writer.writerow(CHAIN_FIELDS)
        writer.writerows(rows)


def write_csv(path: Path, fields: tuple[str, ...], rows: Iterable[Mapping]) -> None:
    """Daily ledgers and the public comparison share the Excel-compatible encoding."""
    with path.open('w', encoding='utf-8-sig', newline='') as stream:
        writer = csv.DictWriter(stream, fields)
        writer.writeheader()
        writer.writerows(rows)


def sessions(path: Path, start: date | None, end: date | None) -> dict[date, float | None]:
    """Read only the dated rates. A missing value still records a market session."""
    result = {}
    with path.open(encoding='utf-8-sig', newline='') as f:
        for row in csv.DictReader(f):
            day = date.fromisoformat(row['trade_date'])
            if (start is None or start <= day) and (end is None or day <= end):
                if day in result:
                    raise ValueError(f'参考交易日重复: {day}')
                rate = row['shibor_1m_pct'].strip()
                result[day] = float(rate) if rate else None
    return result


def load_ledger(path: Path) -> dict[str, dict[str, str]]:
    rows = {}
    if path.exists():
        with path.open(encoding='utf-8-sig', newline='') as data:
            for row in csv.DictReader(data):
                day = row['trade_date']
                if day in rows:
                    raise ValueError(f'{path}: 重复交易日 {day}')
                rows[day] = row
    return rows


def text_record(fields, row):
    return {k: str(row[k]) if row.get(k) is not None else '' for k in fields}


def write_ledger(path, fields, table):
    write_csv(path, fields, (table[d] for d in sorted(table)))


def _ordered_lines(lines: Iterable[str], path: Path) -> Iterator[str]:
    # Normalized chain and coverage records always start with an unquoted ISO date.
    previous = ''
    for line in lines:
        day = line[:10]
        if day < previous:
            raise ValueError(f'{path}: 行情未按交易日排序 {day}')
        previous = day
        yield line


def merge_slice(old_path, new_path, output, days, *, check_counts):
    """Replace entire accepted sessions, never individual strikes. Inputs must be dated and sorted."""
    with ExitStack() as stack:
        new = stack.enter_context(open_slice(new_path))
        header = new.readline()
        if not header.startswith('trade_date,'):
            raise ValueError(f'{new_path}: 无效的行情表头')
        old: Iterable[str] = ()
        if old_path.is_file():
            existing = stack.enter_context(open_slice(old_path))
            old = existing
            if existing.readline() != header:
                raise ValueError(f'{new_path}: 行情表头与历史不一致')
        counts: Counter[str] = Counter()

        def fresh():
            for line in _ordered_lines(new, new_path):
                day = line[:10]
                if day in days:
                    counts[day] += 1
                    yield line

        retained = (line for line in _ordered_lines(old, old_path) if line[:10] not in days)
        with temporary_output(output) as tmp, slice_writer(tmp, compressed=output.suffix == '.gz') as stream:
            stream.write(header)
            stream.writelines(heapq.merge(retained, fresh(), key=lambda line: line[:10]))
            if check_counts and counts != days:
                raise ValueError(f'{new_path}: 合约行数与逐日统计不一致')
