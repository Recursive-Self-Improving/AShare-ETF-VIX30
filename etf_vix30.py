#!/usr/bin/env python3
"""用 ETF 标准合约收盘价独立复算 QVIX，并用结算价复算旧版固定 30 天类 VIX（年化 %）。

python3 etf_vix30.py 510050 --chain 510050_chain.csv.xz --out /tmp/50.csv
日期 YYYY-MM-DD，cp=C/P，strike、close、settle 单位为元/份，两套价格不互补。
--reference 只读同日 1M Shibor；默认取本 ETF 的逐日表。计算约定、误差核验见 README。
"""
import argparse
from datetime import date
from pathlib import Path
from tempfile import TemporaryDirectory

import fetch_chinext, fetch_sse_etf
from qvix import CLOSE, estimate, parity_forward, strip_variance
from vix30.calculations.etf import settlement_vix30 as _settlement_vix30
from vix30.chains import chain_days, daily_rows, listed_strips, read_chain
from vix30.files import sessions, storage_path, write_daily
from vix30.markets import DAILY_FIELDS, ETFS, LISTING_DATES, chain_name, coverage_path, ledger_name
from vix30.progress import detail

__all__ = ['CLOSE', 'DAILY_FIELDS', 'LISTING_DATES', '_settlement_vix30', 'chain_days', 'coverage_path', 'estimate',
           'fetch_days', 'listed_strips', 'main', 'parity_forward', 'read_chain', 'sessions', 'strip_variance']

def fetch_days(etf, start, end, rates, chain_path):
    """Only 510050 keeps diagnostic rows for unverified archive sessions."""
    start = max(start, LISTING_DATES[etf])
    if ETFS[etf].exchange == 'SZSE':
        days, *_ = fetch_chinext.fetch_chain(start, end, chain_path)
    else:
        verified, *_, calendar = fetch_sse_etf.fetch_chain(etf, start, end, chain_path)
        days = calendar if ETFS[etf].include_unverified else verified
    detail(f'计算 {len(days)} 个交易日的波动率')
    return list(daily_rows(etf, chain_path, start, end, rates, days, ordered=True))

def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument('etf', choices=LISTING_DATES)
    p.add_argument('--chain', type=Path, help='已有的标准合约链（CSV、CSV.XZ 或 CSV.GZ），未指定时下载到当前目录')
    p.add_argument('--reference', type=Path, help='含同日 1M Shibor 的逐日表')
    p.add_argument('--start', type=date.fromisoformat)
    p.add_argument('--end', type=date.fromisoformat)
    p.add_argument('--out', type=Path, help='默认 <ETF>_vix30_daily.csv')
    args = p.parse_args()
    own_ledger = Path(ledger_name(args.etf))
    reference = args.reference or own_ledger
    rates = sessions(reference, args.start, args.end)
    start = max(args.start or date.min, LISTING_DATES[args.etf])
    end = args.end or (date.max if args.chain else max(rates, default=date.today()))
    if args.chain:
        calendar = rates if reference.resolve() == own_ledger.resolve() else ()
        rows = list(chain_days(args.etf, args.chain, start, end, rates, calendar))
    else:
        chain = storage_path(Path(chain_name(args.etf)))
        with TemporaryDirectory(dir=chain.parent) as directory:
            staged = Path(directory) / chain.name
            rows = fetch_days(args.etf, start, end, rates, staged)
            if rows:
                staged.replace(chain)
                if ETFS[args.etf].coverage:
                    coverage_path(staged).replace(coverage_path(chain))
    if not rows: p.error('请求区间无可用交易日，未写输出')
    write_daily(args.out or own_ledger, DAILY_FIELDS, rows, '个交易日；')

if __name__ == '__main__': main()
