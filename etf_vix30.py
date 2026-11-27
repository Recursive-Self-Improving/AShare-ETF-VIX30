#!/usr/bin/env python3
"""按标准 ETF 期权日结算价计算30自然日类 VIX、近平值 IV。Python 3.10+，仅标准库。

解压整包后运行：python3 etf_vix30.py 510050（或 159915、588000）。
默认调用对应抓取脚本。离线复算可加 --chain <ETF>_chain.csv.gz。
510050 默认从自己的逐日表读取同日 1M Shibor；其他 ETF 默认读取 ho_vix30_daily.csv。
输入链：单个标的、未调整的标准合约，trade_date,expiry,strike,cp,settle,contract_code。
日期 YYYY-MM-DD；cp=C/P；价格单位元/份；settle 只取对应交易日的结算价。
missing_rate＝当日缺 Shibor；missing_chain＝已知交易日无可用合约；
no_bracket＝无法插值30天；insufficient_chain＝不足以计算类VIX。均不外推、不跨日补值。
所有波动率列单位为年化百分数。
创业板 missing_in_used_terms 按深交所挂牌表核对30天所用期限缺少正结算价的合约数（包括实值档）；
0＝完整，正数＝所用期限缺少报价，空＝不适用或没有挂牌覆盖表，并非没有缺口。
"""
import argparse
import csv
import gzip
import math
from tempfile import TemporaryDirectory
from collections import Counter
from datetime import date
from pathlib import Path

import fetch_chinext
import fetch_sse_etf
from fetch_chinext import coverage_path
from ho_vix30 import FIELDS, daily

LISTING_DATES = {'159915': fetch_chinext.LISTED, **fetch_sse_etf.LISTING_DATES}
DAILY_FIELDS = ('etf', *FIELDS, 'standard_contracts', 'missing_in_used_terms')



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
        for row in csv.DictReader(f):
            day = date.fromisoformat(row['trade_date'])
            if not start <= day <= end:
                continue
            expiry = date.fromisoformat(row['expiry'])
            if expiry < day:
                raise ValueError(f'{day}: 合约 {row["contract_code"]} 已到期')
            k, q, cp = float(row['strike']), float(row['settle']), row['cp']
            if cp not in ('C', 'P') or not (0 < k < math.inf and 0 < q < math.inf):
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
        rate = rates.get(day)
        strip = books.get(day)
        if not strip:
            row = {'trade_date': day, 'shibor_1m_pct': rate, 'status': 'missing_chain'}
        else:
            expected = listed.get(day, {})
            for expiry in expected:
                strip.setdefault(expiry, {})  # Don't skip over a wholly missing maturity.
            row = daily(day, strip, {exp: exp for exp in strip}, None, rate)
            if 'short_expiry' in row and 'long_expiry' in row:
                used = {row['short_expiry'], row['long_expiry']}
                if used <= expected.keys():
                    gaps = [expected[e] - sum(map(len, strip[e].values())) for e in used]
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
    reference = args.reference or Path('510050_vix30_daily.csv' if args.etf == '510050' else 'ho_vix30_daily.csv')
    rates = sessions(reference, args.start, args.end)
    start = max(args.start or LISTING_DATES[args.etf], LISTING_DATES[args.etf])
    end = args.end or (date.max if args.chain else max(rates, default=date.today()))
    if args.chain:
        rows = list(chain_days(args.etf, args.chain, start, end, rates))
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
