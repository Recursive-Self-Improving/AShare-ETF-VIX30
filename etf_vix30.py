#!/usr/bin/env python3
"""按标准 ETF 期权日结算价计算30自然日类 VIX、近平值 IV。Python 3.10+，仅标准库。

解压整包后运行：python3 etf_vix30.py 159915  或  python3 etf_vix30.py 588000。
默认调用对应抓取脚本。离线复算可加 --chain 159915_chain.csv.gz 或 --chain 588000_chain.csv.gz。
区间取自 ho_vix30_daily.csv（仅用交易日和当日1M Shibor）；更新至新交易日先运行 ho_vix30.py。
输入链：单个标的、未调整的标准合约，trade_date,expiry,strike,cp,settle,contract_code。
日期 YYYY-MM-DD；cp=C/P；价格单位元/份；settle 只取对应交易日的结算价。
输出每个参考交易日一行。missing_chain＝没有源行情；no_bracket＝无法插值30天；
insufficient_chain＝不足以计算类VIX。均不外推、不跨日补值。所有波动率列单位为年化百分数。
创业板 missing_in_used_terms 按深交所挂牌表核对30天所用期限缺少正结算价的合约数（包括实值档）；
0＝完整，正数＝所用期限缺少报价，空＝不适用或没有挂牌覆盖表，并非没有缺口。
"""
import argparse
import csv
import gzip
import math
import subprocess
import sys
from collections import Counter
from datetime import date
from pathlib import Path

from fetch_chinext import coverage_path
from ho_vix30 import FIELDS, daily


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
    if not result:
        raise ValueError('参考文件中没有本区间交易日')
    return result


def read_chain(path, days):
    # Exchange expiries, not expiry guesses based on calendar month or futures.
    books = {}
    contracts = Counter()
    first, last = min(days), max(days)
    opener = gzip.open if path.suffix == '.gz' else open
    with opener(path, 'rt', encoding='utf-8-sig', newline='') as f:
        for row in csv.DictReader(f):
            day = date.fromisoformat(row['trade_date'])
            if not first <= day <= last:
                continue
            if day not in days:
                raise ValueError(f'{day}: 输入行情不在参考交易日历中')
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
    if not books:
        raise ValueError('输入链没有落在参考交易日范围内的合约')
    return books, contracts


def listed_strips(path):
    result = {}
    with path.open(encoding='utf-8-sig', newline='') as f:
        for r in csv.DictReader(f):
            day, expiry = date.fromisoformat(r['trade_date']), date.fromisoformat(r['expiry'])
            result.setdefault(day, {})[expiry] = int(r['listed_standard_contracts'])
    return result


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument('etf', choices=('159915', '588000'))
    p.add_argument('--chain', type=Path, help='已有的标准合约链；不指定则下载到当前目录')
    p.add_argument('--reference', type=Path, default=Path('ho_vix30_daily.csv'))
    p.add_argument('--start', type=date.fromisoformat)
    p.add_argument('--end', type=date.fromisoformat)
    p.add_argument('--out', type=Path, help='默认 <ETF>_vix30_daily.csv')
    args = p.parse_args()
    rates = sessions(args.reference, args.start, args.end)
    chain = args.chain
    if chain is None:
        fetcher = 'fetch_chinext.py' if args.etf == '159915' else 'fetch_star50.py'
        chain = Path(f'{args.etf}_chain.csv.gz')
        flags = ['--refresh'] if args.etf == '159915' else []
        subprocess.run([sys.executable, str(Path(__file__).with_name(fetcher)), *flags,
                        '--start', str(min(rates)), '--end', str(max(rates)), '--out', str(chain)], check=True)
    books, counts = read_chain(chain, rates)
    coverage = coverage_path(chain)
    listed = listed_strips(coverage) if args.etf == '159915' and coverage.is_file() else {}
    out = args.out or Path(f'{args.etf}_vix30_daily.csv')
    statuses = Counter()
    with out.open('w', newline='', encoding='utf-8-sig') as f:
        writer = csv.DictWriter(f, fieldnames=('etf', *FIELDS, 'standard_contracts', 'missing_in_used_terms'))
        writer.writeheader()
        for day in sorted(rates):
            strip = books.get(day)
            if strip:
                for expiry in listed.get(day, {}):
                    strip.setdefault(expiry, {})  # Don't skip over a wholly missing maturity.
                # All keys already are the true expiries; the HO lookup/cache is never invoked.
                row = daily(day, strip, {exp: exp for exp in strip}, None, rates[day])
                if day in listed and 'short_expiry' in row and 'long_expiry' in row:
                    used = {row['short_expiry'], row['long_expiry']}
                    gaps = [listed[day][e] - sum(map(len, strip[e].values())) for e in used]
                    if min(gaps) < 0:
                        raise ValueError(f'{day}: 实际合约数超过挂牌数，请核对期权链与挂牌表')
                    row['missing_in_used_terms'] = sum(gaps)
            else:
                row = {'trade_date': day, 'shibor_1m_pct': rates[day], 'status': 'missing_chain'}
            statuses[row['status']] += 1
            writer.writerow(dict(row, etf=args.etf, standard_contracts=counts[day]))
    print(f'{out}: {min(rates)} .. {max(rates)} | {len(rates)} 个交易日，{len(books)} 天有合约行情；{dict(statuses)}')


if __name__ == '__main__':
    main()
