"""Recompute or stage one market at a time, keeping input dates, ledgers and chains in sync."""
from collections import Counter
from collections.abc import Iterable
from datetime import date
from pathlib import Path

from .chains import UnsortedChainError, daily_rows
from .files import load_ledger, merge_slice, sessions, text_record, write_ledger
from .markets import (
    DAILY_FIELDS,
    ETF_READINGS,
    ETFS,
    HO_FIELDS,
    HO_READINGS,
    LISTING_DATES,
    chain_name,
    coverage_path,
    ledger_name,
)

Record = dict[str, str]
Ledger = dict[str, Record]
Tables = dict[str, Ledger]


def _rebuild_etf(root: Path, market: str, first: date) -> Ledger:
    rates = sessions(root / ledger_name(market), first, None)
    chain = root / chain_name(market)

    def collect(*, ordered: bool) -> Ledger:
        rows = daily_rows(market, chain, first, date.max, rates, rates.keys(), ordered=ordered)
        return {str(row['trade_date']): text_record(DAILY_FIELDS, row) for row in rows}

    try:
        return collect(ordered=True)
    except UnsortedChainError:
        # Late contracts can change earlier readings. Regroup the whole market before writing.
        return collect(ordered=False)


def rebuild_ledgers(root: Path, stage: Path) -> Tables:
    """Offline rebuild. The two inputs from each ETF ledger are its calendar and same-day rates."""
    tables = {'ho': load_ledger(root / ledger_name('ho'))}
    for market, first in LISTING_DATES.items():
        table = _rebuild_etf(root, market, first)
        write_ledger(stage / ledger_name(market), DAILY_FIELDS, table)
        tables[market] = table
    return tables


def historical_rates(tables: Tables, start: date, end: date) -> dict[date, float]:
    """Only dated rates can be shared. The set of rate dates is never a trading calendar."""
    return {date.fromisoformat(d): float(r['shibor_1m_pct']) for table in tables.values()
            for d, r in table.items() if r['shibor_1m_pct'] and str(start) <= d <= str(end)}


def would_lose_data(previous: Record, record: Record, readings: tuple[str, ...]) -> bool:
    """Reject the entire replacement if any previously published indicator would disappear."""
    lost_reading = any(previous.get(k) and not record[k] for k in readings)
    lost_chain = int(previous.get('standard_contracts') or 0) > 0 and not int(record.get('standard_contracts') or 0)
    return lost_reading or lost_chain


def select_sessions(market: str, first: date, end: date, table: Ledger,
                    incoming: Iterable[dict]) -> tuple[Ledger, int]:
    fields, readings = (HO_FIELDS, HO_READINGS) if market == 'ho' else (DAILY_FIELDS, ETF_READINGS)
    accepted = {}
    seen = set()
    for row in incoming:
        day = row['trade_date']
        if not first <= day <= end or day in seen:
            raise ValueError(f'{market}: 数据源日期越界或重复 {day}')
        seen.add(day)
        key = day.isoformat()
        record = text_record(fields, row)
        if not would_lose_data(table.get(key, {}), record, readings):
            accepted[key] = record
    return accepted, len(seen) - len(accepted)


def _merge_etf_files(root: Path, stage: Path, market: str, chain: Path, accepted: Ledger) -> None:
    counts = {d: int(r['standard_contracts']) for d, r in accepted.items() if int(r['standard_contracts'] or 0)}
    if not counts:
        return
    merge_slice(root / chain.name, chain, stage / chain.name, counts, check_counts=True)
    if ETFS[market].coverage:
        coverage = coverage_path(chain)
        merge_slice(root / coverage.name, coverage, stage / coverage.name, counts, check_counts=False)


def stage_market(root: Path, stage: Path, market: str, first: date, end: date, table: Ledger,
                 incoming: Iterable[dict], chain: Path) -> bool:
    """Only expose the new in-memory table after all of its staged files have succeeded."""
    accepted, kept = select_sessions(market, first, end, table, incoming)
    statuses = Counter(r['status'] for r in accepted.values())
    print(f'{market} {first}..{end}: {len(accepted)} 个交易日，保留原值 {kept} 日；{dict(statuses)}', flush=True)
    if not accepted:
        return False
    if market != 'ho':
        _merge_etf_files(root, stage, market, chain, accepted)
    fields = HO_FIELDS if market == 'ho' else DAILY_FIELDS
    write_ledger(stage / ledger_name(market), fields, table | accepted)
    table.update(accepted)
    return True
