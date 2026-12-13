#!/usr/bin/env python3
"""上证50股指期权（HO）：用日结算价回算30个自然日的年化类VIX和近ATM IV。

Python 3.9+，仅标准库。默认取截至北京时间今天的最近三年，逐中金所已发布的交易日。
例：python3 ho_vix30.py --start 2024-01-01 --end 2024-12-31 --out ho_2024.csv
行情：http://www.cffex.com.cn/cn/lssjxz.html（月度 ZIP；无存档的本月及 ZIP 缺日用中金所日行情表）
到期日：http://www.cffex.com.cn/cn/jycs.html（最后交易日）
1M Shibor：https://data.eastmoney.com/shibor/shibor/001,CNY,201.html（两期限的资金利率代理）

vix30_pct：全部正结算价虚值档（不以成交量冒充买价），K0 取购沽均值；非官方报价版 VIX。
near_atm_iv30_pct：各期限取购沽价差绝对值最小的行权价，用其虚值侧反解 Black 远期 IV。
两列均插值总方差，不外推；status 标记类 VIX。nearest_term_vix_pct 和 nearest_term_atm_iv_pct
是最接近30天的实际上市期限的年化数据（期限见 nearest_dte），不是补填的30天值。波动率单位为百分数。
"""
import argparse
import csv
from calendar import monthrange
from collections import Counter
from datetime import date, datetime
from pathlib import Path

from vix30.calculations import ho
from vix30.calculations.ho import atm_total_variance, term
from vix30.calculations.variance import annual_pct, fixed_bracket, parity_forward, strip_variance
from vix30.files import write_csv
from vix30.markets import HO_FIELDS as FIELDS
from vix30.markets import HO_LISTED as LISTED
from vix30.sources import cffex, shibor
from vix30.sources.cffex import BEIJING, CFFEX, HO, LOG, chains, get
from vix30.sources.cffex import first_weekday as _first_ho_weekday
from vix30.sources.shibor import RATES

__all__ = [
    'BEIJING', 'CFFEX', 'FIELDS', 'HO', 'LISTED', 'LOG', 'RATES', 'annual_pct', 'atm_total_variance', 'bracket',
    'chains', 'contract_expiries', 'daily', 'fetch_days', 'get', 'main', 'monthly_zip', 'parity_forward',
    'rates_by_day', 'strip_variance', 'term',
]


def rates_by_day(start, end):
    return shibor.rates_by_day(start, end, get)


def monthly_zip(ym, cache, current_ym):
    return cffex.monthly_zip(ym, cache, current_ym, get)


def contract_expiries(day, cache):
    return cffex.contract_expiries(day, cache, get)


def _day_chains(day, cache, archive, today):
    return cffex.day_chains(day, cache, archive, today, get)


def bracket(day, books, expiries, cache):
    def maturities():
        for month in sorted(books):
            if month not in expiries:
                expiries.update(contract_expiries(day, cache))
            if month not in expiries:
                raise ValueError(f'交易参数缺少 HO{month} 最后交易日')
            yield expiries[month], month

    return fixed_bracket(day, maturities())


def daily(day, books, expiries, cache, rate):
    lower, upper = bracket(day, books, expiries, cache) if books and rate is not None else (None, None)
    return ho.daily(day, books, lower, upper, rate)


def fetch_days(start, end, rates, cache):
    """Yield published HO daily rows in inclusive date order, from LISTED onward.

    `rates` maps dates to percentages. Missing rates keep the `missing_rate`
    status. Missing/invalid settlement or required expiry data is logged, not
    replaced with close prices, guessed expiries, or placeholder rows.
    """
    today = datetime.now(BEIJING).date()
    expiries: dict[str, date] = {}
    sessions = cffex.settlements(start, end, rates, cache, today, load_month=monthly_zip, load_day=_day_chains)
    for day, books in sessions:
        try:
            row = daily(day, books, expiries, cache, rates.get(day))
        except (OSError, ValueError, csv.Error) as exc:
            LOG.warning('CFFEX 到期日参数 %s 不可用: %s', day, exc)
            continue
        yield row


def main():
    today = datetime.now(BEIJING).date()
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('--start', type=date.fromisoformat, help='含此日，YYYY-MM-DD')
    parser.add_argument('--end', type=date.fromisoformat, default=today, help='含此日，默认北京时间今天')
    parser.add_argument('--out', type=Path, default=Path('ho_vix30_daily.csv'))
    parser.add_argument('--cache', type=Path, default=Path('.ho50-cache'), help='缓存历史结算文件和交易参数表')
    args = parser.parse_args()
    end = args.end
    y = end.year - 3
    start = args.start or date(y, end.month, min(end.day, monthrange(y, end.month)[1]))
    if not start <= end <= today:
        parser.error('需要 start <= end <= 北京时间今天')
    start = _first_ho_weekday(start)
    rates = rates_by_day(start, end) if start <= end else {}
    results = list(fetch_days(start, end, rates, args.cache))
    if not results:
        parser.exit(1, '区间内没有已发布的交易日数据。\n')
    write_csv(args.out, FIELDS, results)
    print(f"{args.out}: {results[0]['trade_date']} .. {results[-1]['trade_date']} | "
          f"{len(results)} 日 | {dict(Counter(r['status'] for r in results))}")


if __name__ == '__main__':
    main()
