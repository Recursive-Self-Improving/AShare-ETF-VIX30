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
import io
import json
import logging
import math
import re
from calendar import monthrange
from collections import Counter
from contextlib import nullcontext
from datetime import date, datetime, timedelta, timezone
from itertools import groupby
from pathlib import Path
from urllib.error import HTTPError
from urllib.parse import urlencode
from urllib.request import Request, urlopen
from zipfile import BadZipFile, ZipFile

CFFEX = 'http://www.cffex.com.cn/sj'
RATES = 'https://datacenter-web.eastmoney.com/api/data/v1/get'
HO = re.compile(r'HO(\d{4})-([CP])-(\d+(?:\.\d+)?)')
LISTED = date(2022, 12, 19)
BEIJING = timezone(timedelta(hours=8))
LOG = logging.getLogger(__name__)
FIELDS = ('trade_date', 'vix30_pct', 'near_atm_iv30_pct', 'status',
          'nearest_term_vix_pct', 'nearest_term_atm_iv_pct', 'nearest_dte', 'short_expiry', 'long_expiry',
          'short_strikes', 'long_strikes', 'shibor_1m_pct')


def get(url):
    with urlopen(Request(url, headers={'User-Agent': 'Mozilla/5.0'}), timeout=30) as response:
        # CFFEX redirects unpublished files to a branded error page with HTTP 200.
        if url.startswith(CFFEX + '/') and response.geturl().endswith('/error_page/error_404.html'):
            raise HTTPError(url, 404, 'CFFEX 文件未发布', None, None)
        return response.read()


def rates_by_day(start, end):
    """Fetch observed 1M Shibor percentages; transport and schema errors propagate."""
    if start > end:
        return {}
    query = {'reportName': 'RPT_IMP_INTRESTRATEN', 'columns': 'REPORT_DATE,IR_RATE',
             'filter': '(MARKET_CODE="001")(CURRENCY_CODE="CNY")(INDICATOR_ID="201")'
                       f"(REPORT_DATE>='{start}')(REPORT_DATE<='{end}')",
             'sortColumns': 'REPORT_DATE', 'sortTypes': '-1', 'pageSize': 500,
             'source': 'WEB', 'client': 'WEB'}
    page = 1
    rates = {}
    while True:
        payload = json.loads(get(RATES + '?' + urlencode(dict(query, pageNumber=page))))
        if not isinstance(payload, dict):
            raise ValueError('Shibor 响应不是 JSON 对象')
        result = payload.get('result')
        if (page == 1 and result is None and payload.get('success') is False
                and payload.get('code') == 9201 and payload.get('message') == '返回数据为空'):
            return rates
        if payload.get('success') is not True or payload.get('code') != 0 or not isinstance(result, dict):
            raise ValueError(f'Shibor 数据不可用: {payload.get("code")} {payload.get("message")}')
        pages, rows = result.get('pages'), result.get('data')
        if type(pages) is not int or not isinstance(rows, list):
            raise ValueError(f'Shibor 第 {page} 页缺少有效分页数据')
        if page == 1 and pages == 0 and not rows:
            return rates
        if pages < page or not rows:
            raise ValueError(f'Shibor 第 {page} 页意外为空或超出页数 {pages}')
        for row in rows:
            try:
                observation = date.fromisoformat(row['REPORT_DATE'][:10])
                rate = float(row['IR_RATE']) if row['IR_RATE'] is not None else None
                if not start <= observation <= end or (rate is not None and not math.isfinite(rate)):
                    raise ValueError
            except (KeyError, TypeError, ValueError) as exc:
                raise ValueError(f'Shibor 第 {page} 页含无效观测: {row!r}') from exc
            if rate is not None:
                rates[observation] = rate
        if page >= pages:
            return rates
        page += 1


def monthly_zip(ym, cache, current_ym):
    path = cache / f'{ym}.zip'
    if path.exists():
        return ZipFile(path)
    url = f'{CFFEX}/historysj/{ym}/zip/{ym}.zip'
    raw = get(url)
    try:
        archive = ZipFile(io.BytesIO(raw))
    except BadZipFile as exc:
        raise ValueError(f'未取到月度 ZIP（可能尚未发布）: {url}') from exc
    if ym < current_ym:  # 本月文件还在追加；下次运行须重新取。
        path.write_bytes(raw)
    return archive


def contract_expiries(day, cache):
    stamp = day.strftime('%Y%m%d')
    path = cache / f'params_{stamp}.csv'
    url = f'{CFFEX}/jycs/{stamp[:6]}/{stamp[6:]}/{stamp}_1.csv'
    raw = path.read_bytes() if path.exists() else get(url)
    rows = csv.reader(io.StringIO(raw.decode('gb18030')))
    header = next((r for r in rows if '合约代码' in r and '最后交易日' in r), None)
    if header is None:
        raise ValueError(f'缺少交易参数表头: {url}')
    symbol, expiry = header.index('合约代码'), header.index('最后交易日')
    dates = {}
    for r in rows:
        if len(r) > symbol and (m := HO.fullmatch(r[symbol].strip())):
            if len(r) <= expiry:
                raise ValueError(f'HO 交易参数缺少最后交易日: {url}')
            month = m[1]
            if month not in dates:
                dates[month] = datetime.strptime(r[expiry].strip(), '%Y%m%d').date()
    if not dates:
        raise ValueError(f'无 HO 到期日: {url}')
    if not path.exists():
        path.write_bytes(raw)
    return dates


def chains(stream):
    rows = csv.reader(stream)
    header = [s.strip() for s in next(rows, [])]
    symbol, settle = header.index('合约代码'), header.index('今结算')
    books = {}
    for r in rows:
        if len(r) <= symbol or not (m := HO.fullmatch(r[symbol].strip())):
            continue
        if len(r) <= settle:
            raise ValueError(f'{r[symbol]} 缺少今结算字段')
        pair = books.setdefault(m[1], {}).setdefault(float(m[3]), {})
        value = r[settle].strip()
        if value not in ('', '-', '--'):
            price = float(value)
            if price > 0 and math.isfinite(price):
                pair[m[2]] = price
    return books


def bracket(day, books, expiries, cache):
    target = day + timedelta(days=30)
    lower = None
    for month in sorted(books):
        if month not in expiries:
            expiries.update(contract_expiries(day, cache))
        if month not in expiries:
            raise ValueError(f'交易参数缺少 HO{month} 最后交易日')
        expiry = expiries[month]  # 交易所最后交易日，含节假日顺延，不从合约代码猜日期。
        if expiry <= day:
            continue
        if expiry <= target:
            lower = (expiry, month)
        if expiry >= target:
            return lower, (expiry, month)
    return lower, None


def atm_total_variance(fwd, strike, undiscounted_otm):
    # Invert in total standard deviation, so the result is sigma^2 * T.
    call = strike >= fwd
    if not 0 < undiscounted_otm < (fwd if call else strike):
        return None
    log_fk = math.log(fwd / strike)
    lo, hi = 0.0, 16.0
    for _ in range(56):
        s = (lo + hi) / 2
        d1 = log_fk / s + s / 2
        d2 = d1 - s
        if call:
            price = (fwd * math.erfc(-d1 / math.sqrt(2)) - strike * math.erfc(-d2 / math.sqrt(2))) / 2
        else:
            price = (strike * math.erfc(d2 / math.sqrt(2)) - fwd * math.erfc(d1 / math.sqrt(2))) / 2
        if price < undiscounted_otm:
            lo = s
        else:
            hi = s
    return ((lo + hi) / 2) ** 2


def term(book, days, rate_pct):
    """Return strip and near-ATM total variances independently, plus the number of strip strikes."""
    strikes = sorted(book)
    paired = [k for k in strikes if 'C' in book[k] and 'P' in book[k]]
    if not paired:
        return None, None, 0
    star = min(paired, key=lambda k: abs(book[k]['C'] - book[k]['P']))
    growth = 1 + rate_pct * days / 36000  # flat 1M Shibor, simple ACT/360; equals exp(rT)
    fwd = star + growth * (book[star]['C'] - book[star]['P'])
    if fwd <= 0:
        return None, None, 0
    otm = book[star]['C' if star >= fwd else 'P']
    atm = atm_total_variance(fwd, star, growth * otm)
    k0 = max((k for k in strikes if k <= fwd), default=None)
    if k0 is None or k0 not in paired:
        return None, atm, 0
    points = []
    for k in strikes:
        if k == k0:
            q = (book[k]['C'] + book[k]['P']) / 2
        else:
            q = book[k].get('P' if k < k0 else 'C')
        if q is not None:
            points.append((k, q))
    if not points[0][0] < k0 < points[-1][0]:
        return None, atm, len(points)
    terms = []
    for i, (k, q) in enumerate(points):
        if i == 0:
            dk = points[1][0] - k
        elif i == len(points) - 1:
            dk = k - points[-2][0]
        else:
            dk = (points[i+1][0] - points[i-1][0]) / 2
        terms.append(dk * q / (k * k))
    total = 2 * growth * math.fsum(terms) - (fwd / k0 - 1) ** 2
    if not math.isfinite(total) or total <= 0:
        return None, atm, len(points)
    return total, atm, len(points)


def annual_pct(total, days):
    return round(100 * math.sqrt(365 * total / days), 5)


def daily(day, books, expiries, cache, rate):
    row = {'trade_date': day, 'shibor_1m_pct': rate}
    if not books or rate is None:
        return dict(row, status='no_ho' if not books else 'missing_rate')
    lower, upper = bracket(day, books, expiries, cache)
    values = {}
    for side, node in [('short', lower), ('long', upper)]:
        if node is None:
            continue
        expiry, month = node
        days = (expiry - day).days
        if days not in values:
            values[days] = term(books[month], days, rate)
        row[side + '_expiry'] = expiry
        row[side + '_strikes'] = values[days][2]
    if values:
        days = min(values, key=lambda d: (abs(d - 30), d))
        row['nearest_dte'] = days
        for i, name in enumerate(('nearest_term_vix_pct', 'nearest_term_atm_iv_pct')):
            if values[days][i] is not None:
                row[name] = annual_pct(values[days][i], days)
    if lower is None or upper is None:
        return dict(row, status='no_bracket')
    d1, d2 = min(values), max(values)
    w = (d2 - 30) / (d2 - d1) if d1 != d2 else 1.0
    for i, name in enumerate(('vix30_pct', 'near_atm_iv30_pct')):
        a, b = values[d1][i], values[d2][i]
        if a is not None and b is not None:
            row[name] = annual_pct(w * a + (1 - w) * b, 30)
    if 'vix30_pct' not in row:
        return dict(row, status='insufficient_chain')
    return dict(row, status='exact_30d' if d1 == d2 else 'interpolated')


def _day_chains(day, cache, archive, today):
    stamp = f'{day:%Y%m%d}'
    if archive is not None:
        try:
            with archive.open(f'{stamp}_1.csv') as raw, io.TextIOWrapper(raw, encoding='gb18030', newline='') as text:
                return chains(text)
        except KeyError:
            pass  # 月末 ZIP 可能缺最后一个交易日。
        except (OSError, ValueError, BadZipFile, csv.Error) as exc:
            LOG.warning('CFFEX 月度结算 %s 无法读取，改查日结算: %s', day, exc)
    path = cache / f'settlement_{stamp}.csv'
    cached = path.exists()
    url = f'{CFFEX}/hqsj/rtj/{stamp[:6]}/{stamp[6:]}/{stamp}_1.csv'
    raw = path.read_bytes() if cached else get(url)
    with io.TextIOWrapper(io.BytesIO(raw), encoding='gb18030', newline='') as text:
        books = chains(text)
    if not cached and day < today:
        path.write_bytes(raw)
    return books


def _first_ho_weekday(start):
    start = max(start, LISTED)
    if start.weekday() >= 5:
        start += timedelta(days=7 - start.weekday())
    return start


def fetch_days(start, end, rates, cache):
    """Yield published HO daily rows in inclusive date order, from LISTED onward.

    `rates` maps dates to percentages. Missing rates keep the `missing_rate`
    status. Missing/invalid settlement or required expiry data is logged, not
    replaced with close prices, guessed expiries, or placeholder rows.
    """
    today = datetime.now(BEIJING).date()
    start, end = _first_ho_weekday(start), min(end, today)
    if end < start:
        return
    cache.mkdir(parents=True, exist_ok=True)
    expiries = {}
    current_ym = today.strftime('%Y%m')
    days = (start + timedelta(days=offset) for offset in range((end - start).days + 1))
    for ym, month_days in groupby((day for day in days if day.weekday() < 5), key=lambda day: day.strftime('%Y%m')):
        LOG.info('HO %s：读取交易所结算及到期参数', ym)
        archive = None
        if ym < current_ym or (cache / f'{ym}.zip').exists():
            try:
                archive = monthly_zip(ym, cache, current_ym)
            except (OSError, ValueError, BadZipFile) as exc:
                LOG.warning('CFFEX 月度结算 %s 无法读取，改查日结算: %s', ym, exc)
        with archive if archive is not None else nullcontext():
            members = set(archive.namelist()) if archive is not None else set()
            for day in month_days:
                rate = rates.get(day)
                if rate is None and f'{day:%Y%m%d}_1.csv' not in members and not (cache / f'settlement_{day:%Y%m%d}.csv').is_file():
                    # Neither an observed rate nor a known settlement: no computable day to recover online.
                    continue
                try:
                    books = _day_chains(day, cache, archive, today)
                except HTTPError as exc:
                    if exc.code == 404 and rate is None:
                        # No publication and no Shibor observation do not establish a session.
                        LOG.info('CFFEX 日结算 %s 未发布，交易日未确认', day)
                    else:
                        LOG.warning('CFFEX 日结算 %s 不可用: %s', day, exc)
                    continue
                except (OSError, ValueError, csv.Error) as exc:
                    LOG.warning('CFFEX 日结算 %s 不可用: %s', day, exc)
                    continue
                try:
                    row = daily(day, books, expiries, cache, rate)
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
    with args.out.open('w', newline='', encoding='utf-8-sig') as f:
        out = csv.DictWriter(f, fieldnames=FIELDS)
        out.writeheader()
        out.writerows(results)
    print(f"{args.out}: {results[0]['trade_date']} .. {results[-1]['trade_date']} | "
          f"{len(results)} 日 | {dict(Counter(r['status'] for r in results))}")


if __name__ == '__main__':
    main()
