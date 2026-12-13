#!/usr/bin/env python3
"""用 ETF 标准合约收盘价独立复算 QVIX，并用结算价复算旧版固定 30 天类 VIX（年化 %）。

python3 etf_vix30.py 510050 --chain 510050_chain.csv.gz --out /tmp/50.csv
日期 YYYY-MM-DD，cp=C/P，strike、close、settle 单位为元/份，两套价格不互补。
--reference 只读同日 1M Shibor；默认取本 ETF 的逐日表。计算约定、误差核验见 README。
"""
import argparse
from collections import Counter
from datetime import date
from pathlib import Path
from tempfile import TemporaryDirectory

import fetch_chinext
import fetch_sse_etf
from vix30.calculations.etf import CLOSE, estimate
from vix30.calculations.etf import settlement_vix30 as _settlement_vix30
from vix30.calculations.variance import parity_forward, strip_variance
from vix30.chains import chain_days, daily_rows, listed_strips, read_chain
from vix30.files import sessions, write_csv
from vix30.markets import DAILY_FIELDS, ETFS, LISTING_DATES, chain_name, coverage_path, ledger_name

__all__ = [
    'CLOSE',
    'DAILY_FIELDS',
    'LISTING_DATES',
    '_settlement_vix30',
    'chain_days',
    'coverage_path',
    'estimate',
    'fetch_days',
    'listed_strips',
    'main',
    'parity_forward',
    'read_chain',
    'sessions',
    'strip_variance',
]


def fetch_days(etf, start, end, rates, chain_path):
    """Fetch inclusive ETF sessions into a staging chain and return daily rows.

    `rates` maps date to 1M Shibor in percent. Missing rates never supply a calendar.
    510050 的行情已覆盖但未通过标准链核对的交易日保留缺失诊断。
    """
    start = max(start, LISTING_DATES[etf])
    if ETFS[etf].exchange == 'SZSE':
        days, _, _, _ = fetch_chinext.fetch_chain(start, end, chain_path)
    else:
        verified, _, _, _, _, calendar = fetch_sse_etf.fetch_chain(etf, start, end, chain_path)
        days = calendar if ETFS[etf].include_unverified else verified
    return list(daily_rows(etf, chain_path, start, end, rates, days, ordered=True))


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument('etf', choices=LISTING_DATES)
    p.add_argument('--chain', type=Path, help='已有的标准合约链；不指定则下载到当前目录')
    p.add_argument('--reference', type=Path, help='含同日 1M Shibor 的逐日表')
    p.add_argument('--start', type=date.fromisoformat)
    p.add_argument('--end', type=date.fromisoformat)
    p.add_argument('--out', type=Path, help='默认 <ETF>_vix30_daily.csv')
    args = p.parse_args()
    own_ledger = Path(ledger_name(args.etf))
    reference = args.reference or own_ledger
    rates = sessions(reference, args.start, args.end)
    start = max(args.start or LISTING_DATES[args.etf], LISTING_DATES[args.etf])
    end = args.end or (date.max if args.chain else max(rates, default=date.today()))
    if args.chain:
        calendar = rates if reference.resolve() == own_ledger.resolve() else ()
        rows = list(chain_days(args.etf, args.chain, start, end, rates, calendar))
    else:
        chain = Path(chain_name(args.etf))
        with TemporaryDirectory(dir=chain.parent) as directory:
            staged = Path(directory) / chain.name
            rows = fetch_days(args.etf, start, end, rates, staged)
            if rows:
                staged.replace(chain)
                if ETFS[args.etf].coverage:
                    coverage_path(staged).replace(coverage_path(chain))
    if not rows:
        p.error('请求区间无可用交易日，未写输出')
    out = args.out or own_ledger
    write_csv(out, DAILY_FIELDS, rows)
    statuses = Counter(row['status'] for row in rows)
    print(f'{out}: {rows[0]["trade_date"]} .. {rows[-1]["trade_date"]} | '
          f'{len(rows)} 个交易日；{dict(statuses)}')


if __name__ == '__main__':
    main()
