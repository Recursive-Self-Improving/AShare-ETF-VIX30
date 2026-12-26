"""Eastmoney 1M Shibor observations, with strict pagination and date checks."""
import json, math
from datetime import date
from itertools import count
from urllib.parse import urlencode
from ..progress import detail

RATES = 'https://datacenter-web.eastmoney.com/api/data/v1/get'

def rates_by_day(start, end, get):
    if start > end: return {}
    query = {'reportName': 'RPT_IMP_INTRESTRATEN', 'columns': 'REPORT_DATE,IR_RATE',
             'filter': '(MARKET_CODE="001")(CURRENCY_CODE="CNY")(INDICATOR_ID="201")'
                       f"(REPORT_DATE>='{start}')(REPORT_DATE<='{end}')",
             'sortColumns': 'REPORT_DATE', 'sortTypes': '-1', 'pageSize': 500, 'source': 'WEB', 'client': 'WEB'}
    rates = {}
    pages = None
    for page in count(1):
        detail(f'请求第 {page} 页' if pages is None else f'请求第 {page}/{pages} 页')
        payload = json.loads(get(RATES + '?' + urlencode(dict(query, pageNumber=page))))
        if not isinstance(payload, dict): raise ValueError('Shibor 响应不是 JSON 对象')
        result, success, code = payload.get('result'), payload.get('success'), payload.get('code')
        if page == 1 and result is None and success is False and code == 9201 and payload.get('message') == '返回数据为空':
            return rates
        if success is not True or code != 0 or not isinstance(result, dict):
            raise ValueError(f'Shibor 数据不可用: {code} {payload.get("message")}')
        pages, rows = result.get('pages'), result.get('data')
        if type(pages) is not int or not isinstance(rows, list):
            raise ValueError(f'Shibor 第 {page} 页缺少有效分页数据')
        if page == 1 and pages == 0 and not rows: return rates
        if pages < page or not rows: raise ValueError(f'Shibor 第 {page} 页意外为空或超出页数 {pages}')
        for row in rows:
            try:
                day = date.fromisoformat(row['REPORT_DATE'][:10])
                rate = float(row['IR_RATE']) if row['IR_RATE'] is not None else None
                if not start <= day <= end or (rate is not None and not math.isfinite(rate)):
                    raise ValueError
            except (KeyError, TypeError, ValueError) as exc:
                raise ValueError(f'Shibor 第 {page} 页含无效观测: {row!r}') from exc
            if rate is not None:
                rates[day] = rate
        if page == pages: return rates
