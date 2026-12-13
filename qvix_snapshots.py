#!/usr/bin/env python3
"""从单只 ETF 的同步标准合约盘口截面复算 QVIX。默认每个时间戳一行；--ohlc 按日汇总所给样本。"""
import argparse
import csv
import sys
from pathlib import Path

from vix30.calculations.etf import estimate
from vix30.files import sessions
from vix30.markets import LISTING_DATES, ledger_name
from vix30.snapshots import BAR_FIELDS, POINT_FIELDS, REQUIRED, price, sampled_bars, snapshot_points, sse_mark

__all__ = [
    'BAR_FIELDS', 'LISTING_DATES', 'POINT_FIELDS', 'REQUIRED', 'estimate', 'main', 'price',
    'sampled_bars', 'sessions', 'snapshot_points', 'sse_mark',
]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('market', choices=LISTING_DATES)
    parser.add_argument('quotes', type=Path, help='每时间戳为完整截面，只含所选 ETF 的标准期权')
    parser.add_argument('--reference', type=Path, help='trade_date,shibor_1m_pct 逐日表，默认取本 ETF 的逐日表')
    parser.add_argument('--ohlc', action='store_true', help='输出所给截面指数值的 OHLC，不是各合约 OHLC 的组合')
    args = parser.parse_args()
    try:
        rates = sessions(args.reference or Path(ledger_name(args.market)), None, None)
        with args.quotes.open(encoding='utf-8-sig', newline='') as stream:
            points = snapshot_points(stream, args.market, rates)
            writer = csv.DictWriter(sys.stdout, BAR_FIELDS if args.ohlc else POINT_FIELDS, extrasaction='ignore')
            writer.writeheader()
            writer.writerows(sampled_bars(points) if args.ohlc else points)
    except (OSError, ValueError, csv.Error) as exc:
        parser.exit(1, f'{exc}\n')


if __name__ == '__main__':
    main()
