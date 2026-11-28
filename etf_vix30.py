#!/usr/bin/env python3
"""用 ETF 标准合约收盘价独立复算 QVIX，并用结算价复算旧版固定 30 天类 VIX（年化 %）。

python3 etf_vix30.py 510050 --chain 510050_chain.csv.gz --out /tmp/50.csv
日期 YYYY-MM-DD，cp=C/P，strike、close、settle 单位为元/份，两套价格不互补。
--reference 只读同日 1M Shibor；默认取本 ETF 的逐日表。计算约定、误差核验见 README。
"""
import argparse
import csv
import gzip
import math
from tempfile import TemporaryDirectory
from collections import Counter
from datetime import date, datetime
from pathlib import Path

import fetch_chinext
import fetch_sse_etf
from fetch_chinext import coverage_path
from qvix import CLOSE, estimate, parity_forward, strip_variance

LISTING_DATES = {'159915': fetch_chinext.LISTED, **fetch_sse_etf.LISTING_DATES}
DAILY_FIELDS = ('etf', 'trade_date', 'qvix_estimate_pct', 'legacy_vix30_pct', 'status', 'short_expiry', 'long_expiry',
                'short_strikes', 'long_strikes', 'shibor_1m_pct', 'standard_contracts', 'missing_in_used_terms')


def sessions(path, start, end):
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


def read_chain(path, start, end, *, settlements=None):
    # Exchange expiries, not expiry guesses based on calendar month or futures.
    books = {}
    contracts = Counter()
    opener = gzip.open if path.suffix == '.gz' else open
    with opener(path, 'rt', encoding='utf-8-sig', newline='') as f:
        reader = csv.DictReader(f)
        fields = reader.fieldnames or ()
        if 'close' not in fields and (settlements is None or 'settle' not in fields):
            raise ValueError(f'{path}: 缺少 close 列；不能用结算价复算 QVIX 收盘')
        for row in reader:
            day = date.fromisoformat(row['trade_date'])
            if not start <= day <= end:
                continue
            expiry = date.fromisoformat(row['expiry'])
            if expiry < day:
                raise ValueError(f'{day}: 合约 {row["contract_code"]} 已到期')
            k, cp = float(row['strike']), row['cp']
            close = row.get('close')
            q = float(close) if close else None
            if cp not in ('C', 'P') or not 0 < k < math.inf or (q is not None and not 0 < q < math.inf):
                raise ValueError(f'无效标准合约行情: {row}')
            pair = books.setdefault(day, {}).setdefault(expiry, {}).setdefault(k, {})
            if cp in pair:
                raise ValueError(f'{day}/{expiry}/{k}/{cp}: 重复档位，请核对标的及调整合约')
            pair[cp] = q
            contracts[day] += 1
            if settlements is not None and (raw := row.get('settle')):
                settle = float(raw)
                if not 0 < settle < math.inf:
                    raise ValueError(f'无效标准合约结算价: {row}')
                pair = settlements.setdefault(day, {}).setdefault(expiry, {}).setdefault(k, {})
                pair[cp] = settle
    return books, contracts


def listed_strips(path):
    result = {}
    with path.open(encoding='utf-8-sig', newline='') as f:
        for r in csv.DictReader(f):
            day, expiry = date.fromisoformat(r['trade_date']), date.fromisoformat(r['expiry'])
            result.setdefault(day, {})[expiry] = int(r['listed_standard_contracts'])
    return result


def _settlement_vix30(day, books, listed, rate):
    """Pre-QVIX fixed 30 calendar days: strict bracket, but K0 may equal F."""
    if rate is None or not books:
        return None
    short, long = 0, math.inf
    short_expiry = long_expiry = None
    for expiry in books.keys() | listed.keys():
        days = (expiry - day).days
        if days == 30:
            short = long = days
            short_expiry = long_expiry = expiry
            break
        if short < days < 30:
            short, short_expiry = days, expiry
        if 30 < days < long:
            long, long_expiry = days, expiry
    if short_expiry is None or long_expiry is None:
        return None

    def total_variance(expiry, days):
        book = books.get(expiry)
        if not book:
            return None
        strikes = sorted(book)
        growth = 1 + rate * days / 36000  # Same-day 1M Shibor, simple ACT/360.
        _, fwd = parity_forward(book, strikes, growth)
        if fwd is None:
            return None
        total, _ = strip_variance(book, strikes, fwd, growth, strict_floor=False)
        return total

    total = total_variance(short_expiry, short)
    if total is None:
        return None
    if short != long:
        upper = total_variance(long_expiry, long)
        if upper is None:
            return None
        weight = (long - 30) / (long - short)
        total = weight * total + (1 - weight) * upper
    return round(100 * math.sqrt(365 * total / 30), 5)


def chain_days(etf, chain, start, end, rates, days=()):
    settlements = {}
    books, counts = read_chain(chain, start, end, settlements=settlements)
    coverage = coverage_path(chain)
    listed = listed_strips(coverage) if etf == '159915' and coverage.is_file() else {}
    sessions = set(days) | books.keys() | {day for day in listed if start <= day <= end}
    for day in sorted(sessions):
        strip = books.get(day, {})
        expected = listed.get(day, {})
        for expiry in expected:
            strip.setdefault(expiry, {})  # Don't skip over a wholly missing maturity.
        rate = rates.get(day)
        row = estimate(datetime.combine(day, CLOSE), strip, rate)
        legacy = _settlement_vix30(day, settlements.get(day, {}), expected, rate)
        if legacy is not None:
            row['legacy_vix30_pct'] = legacy
        used = {row[key] for key in ('short_expiry', 'long_expiry') if key in row}
        if used and used <= expected.keys():
            gaps = [expected[e] - sum(q is not None for pair in strip[e].values() for q in pair.values())
                    for e in used]
            if min(gaps) < 0:
                raise ValueError(f'{day}: 实际合约数超过挂牌数，请核对期权链与挂牌表')
            row['missing_in_used_terms'] = sum(gaps)
        yield dict(row, etf=etf, standard_contracts=counts[day])


def fetch_sessions(etf, start, end, chain_path):
    """Stage the normalized chain and return dates observed by this ETF's own source."""
    start = max(start, LISTING_DATES[etf])
    if etf == '159915':
        days, _, _, _ = fetch_chinext.fetch_chain(start, end, chain_path)
        return days
    verified, _, _, _, _, bar_days = fetch_sse_etf.fetch_chain(etf, start, end, chain_path)
    # Keep 510050 diagnostics for observed sessions without a verified standard strip.
    return bar_days if etf == '510050' else verified


def fetch_days(etf, start, end, rates, chain_path):
    days = fetch_sessions(etf, start, end, chain_path)
    return list(chain_days(etf, chain_path, start, end, rates, days))


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument('etf', choices=LISTING_DATES)
    p.add_argument('--chain', type=Path, help='已有的标准合约链；不指定则下载到当前目录')
    p.add_argument('--reference', type=Path, help='含同日 1M Shibor 的逐日表')
    p.add_argument('--start', type=date.fromisoformat)
    p.add_argument('--end', type=date.fromisoformat)
    p.add_argument('--out', type=Path, help='默认 <ETF>_vix30_daily.csv')
    args = p.parse_args()
    own_ledger = Path(f'{args.etf}_vix30_daily.csv')
    reference = args.reference or own_ledger
    rates = sessions(reference, args.start, args.end)
    start = max(args.start or LISTING_DATES[args.etf], LISTING_DATES[args.etf])
    end = args.end or (date.max if args.chain else max(rates, default=date.today()))
    if args.chain:
        calendar = rates if reference.resolve() == own_ledger.resolve() else ()
        rows = list(chain_days(args.etf, args.chain, start, end, rates, calendar))
    else:
        chain = Path(f'{args.etf}_chain.csv.gz')
        with TemporaryDirectory(dir=chain.parent) as directory:
            staged = Path(directory) / chain.name
            rows = fetch_days(args.etf, start, end, rates, staged)
            if rows:
                staged.replace(chain)
                if args.etf == '159915':
                    coverage_path(staged).replace(coverage_path(chain))
    if not rows:
        p.error('请求区间无可用交易日，未写输出')
    out = args.out or Path(f'{args.etf}_vix30_daily.csv')
    with out.open('w', newline='', encoding='utf-8-sig') as f:
        writer = csv.DictWriter(f, fieldnames=DAILY_FIELDS)
        writer.writeheader()
        writer.writerows(rows)
    statuses = Counter(row['status'] for row in rows)
    print(f'{out}: {rows[0]["trade_date"]} .. {rows[-1]["trade_date"]} | '
          f'{len(rows)} 个交易日；{dict(statuses)}')


if __name__ == '__main__':
    main()
