#!/usr/bin/env python3
"""用 ETF 标准合约收盘价独立复算期权论坛 QVIX 的日收盘估计（年化 %），不读取论坛指数。

python3 etf_vix30.py 510050 --chain 510050_chain.csv.gz --out /tmp/50.csv
日期 YYYY-MM-DD，cp=C/P，strike、close 单位为元/份。无 close 不用 settle 替代。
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
from qvix import CLOSE, estimate

LISTING_DATES = {'159915': fetch_chinext.LISTED, **fetch_sse_etf.LISTING_DATES}
DAILY_FIELDS = ('etf', 'trade_date', 'qvix_estimate_pct', 'status', 'short_expiry', 'long_expiry',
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


def read_chain(path, start, end):
    # Exchange expiries, not expiry guesses based on calendar month or futures.
    books = {}
    contracts = Counter()
    opener = gzip.open if path.suffix == '.gz' else open
    with opener(path, 'rt', encoding='utf-8-sig', newline='') as f:
        reader = csv.DictReader(f)
        if 'close' not in (reader.fieldnames or ()):
            raise ValueError(f'{path}: 缺少 close 列；不能用结算价复算 QVIX 收盘')
        for row in reader:
            day = date.fromisoformat(row['trade_date'])
            if not start <= day <= end:
                continue
            expiry = date.fromisoformat(row['expiry'])
            if expiry < day:
                raise ValueError(f'{day}: 合约 {row["contract_code"]} 已到期')
            k, cp = float(row['strike']), row['cp']
            q = float(row['close']) if row['close'] else None
            if cp not in ('C', 'P') or not 0 < k < math.inf or (q is not None and not 0 < q < math.inf):
                raise ValueError(f'无效标准合约行情: {row}')
            pair = books.setdefault(day, {}).setdefault(expiry, {}).setdefault(k, {})
            if cp in pair:
                raise ValueError(f'{day}/{expiry}/{k}/{cp}: 重复档位，请核对标的及调整合约')
            pair[cp] = q
            contracts[day] += 1
    return books, contracts


def listed_strips(path):
    result = {}
    with path.open(encoding='utf-8-sig', newline='') as f:
        for r in csv.DictReader(f):
            day, expiry = date.fromisoformat(r['trade_date']), date.fromisoformat(r['expiry'])
            result.setdefault(day, {})[expiry] = int(r['listed_standard_contracts'])
    return result


def chain_days(etf, chain, start, end, rates, days=()):
    books, counts = read_chain(chain, start, end)
    coverage = coverage_path(chain)
    listed = listed_strips(coverage) if etf == '159915' and coverage.is_file() else {}
    sessions = set(days) | books.keys() | {day for day in listed if start <= day <= end}
    for day in sorted(sessions):
        strip = books.get(day, {})
        expected = listed.get(day, {})
        for expiry in expected:
            strip.setdefault(expiry, {})  # Don't skip over a wholly missing maturity.
        row = estimate(datetime.combine(day, CLOSE), strip, rates.get(day))
        used = {row[key] for key in ('short_expiry', 'long_expiry') if key in row}
        if used and used <= expected.keys():
            gaps = [expected[e] - sum(q is not None for pair in strip[e].values() for q in pair.values())
                    for e in used]
            if min(gaps) < 0:
                raise ValueError(f'{day}: 实际合约数超过挂牌数，请核对期权链与挂牌表')
            row['missing_in_used_terms'] = sum(gaps)
        yield dict(row, etf=etf, standard_contracts=counts[day])


def fetch_days(etf, start, end, rates, chain_path):
    """Fetch inclusive ETF sessions into a staging chain and return daily rows.

    `rates` maps date to 1M Shibor in percent. Missing rates never supply a calendar.
    510050 的行情已覆盖但未通过标准链核对的交易日保留缺失诊断。
    """
    start = max(start, LISTING_DATES[etf])
    if etf == '159915':
        days, _, _, _ = fetch_chinext.fetch_chain(start, end, chain_path)
    else:
        verified, _, _, _, _, calendar = fetch_sse_etf.fetch_chain(etf, start, end, chain_path)
        days = calendar if etf == '510050' else verified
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
