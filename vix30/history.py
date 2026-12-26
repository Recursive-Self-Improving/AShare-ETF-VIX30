"""Rebuild or replace whole sessions without losing published observations."""
from collections import Counter
from datetime import date
from .chains import chain_days
from .files import load_ledger, merge_slice, sessions, storage_path, text_record, write_ledger
from .markets import (DAILY_FIELDS, ETF_READINGS, ETFS, HO_FIELDS, HO_READINGS, LISTING_DATES,
                      chain_name, coverage_path, ledger_name)
from .progress import detail, summary

def rebuild_ledgers(root, stage):
    tables = {'ho': load_ledger(root / ledger_name('ho'))}
    for market, first in LISTING_DATES.items():
        detail(f'{market} 读取本地期权链并计算逐日指标')
        rates = sessions(root / ledger_name(market), first, None)
        chain = storage_path(root / chain_name(market))
        rows = chain_days(market, chain, first, date.max, rates, rates)
        tables[market] = {str(r['trade_date']): text_record(DAILY_FIELDS, r) for r in rows}
        write_ledger(stage / ledger_name(market), DAILY_FIELDS, tables[market])
    return tables

def historical_rates(tables, start, end):
    return {date.fromisoformat(d): float(r['shibor_1m_pct']) for table in tables.values()
            for d, r in table.items() if r['shibor_1m_pct'] and str(start) <= d <= str(end)}

def would_lose_data(previous, record, readings):
    lost_chain = int(previous.get('standard_contracts') or 0) > 0 and not int(record.get('standard_contracts') or 0)
    return lost_chain or any(previous.get(k) and not record[k] for k in readings)

def select_sessions(market, first, end, table, incoming):
    fields, readings = (HO_FIELDS, HO_READINGS) if market == 'ho' else (DAILY_FIELDS, ETF_READINGS)
    accepted, seen = {}, set()
    for row in incoming:
        day = row['trade_date']
        if not first <= day <= end or day in seen:
            raise ValueError(f'{market}: 数据源日期越界或重复 {day}')
        seen.add(day)
        key, record = day.isoformat(), text_record(fields, row)
        if not would_lose_data(table.get(key, {}), record, readings):
            accepted[key] = record
    return accepted, len(seen) - len(accepted)

def stage_market(root, stage, market, first, end, table, incoming, chain):
    accepted, kept = select_sessions(market, first, end, table, incoming)
    if not accepted:
        summary(f'{market.upper()} 无可合并的交易日，保留原值 {kept} 日')
        return False
    counts = {d: n for d, r in accepted.items() if (n := int(r.get('standard_contracts') or 0))}
    if counts:
        detail(f'合并期权链，核对 {sum(counts.values())} 条合约记录')
        history = storage_path(root / chain.name)
        merge_slice(history, chain, stage / history.name, counts, check_counts=True)
        if ETFS[market].coverage:
            path = coverage_path(chain)
            merge_slice(root / path.name, path, stage / path.name, counts, check_counts=False)
    # A failed write must never expose an uncommitted reading to another market's reports.
    write_ledger(stage / ledger_name(market), HO_FIELDS if market == 'ho' else DAILY_FIELDS, table | accepted)
    table.update(accepted)
    statuses = Counter(r['status'] for r in accepted.values())
    counts_text = ' '.join(f'{key}={value}' for key, value in statuses.items())
    summary(f'{market.upper()} 已暂存 {len(accepted)} 个交易日，保留原值 {kept} 日', f' | {counts_text}')
    return True
