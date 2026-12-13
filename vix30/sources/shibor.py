"""Eastmoney 1M Shibor observations, with strict pagination and date checks."""
import json
import math
from collections.abc import Callable
from datetime import date
from urllib.parse import urlencode

RATES = 'https://datacenter-web.eastmoney.com/api/data/v1/get'


def rates_by_day(start: date, end: date, get: Callable[[str], bytes]) -> dict[date, float]:
    """Fetch observed 1M Shibor percentages; transport and schema errors propagate."""
    if start > end:
        return {}
    query = {'reportName': 'RPT_IMP_INTRESTRATEN', 'columns': 'REPORT_DATE,IR_RATE',
             'filter': '(MARKET_CODE="001")(CURRENCY_CODE="CNY")(INDICATOR_ID="201")'
                       f"(REPORT_DATE>='{start}')(REPORT_DATE<='{end}')",
             'sortColumns': 'REPORT_DATE', 'sortTypes': '-1', 'pageSize': 500,
             'source': 'WEB', 'client': 'WEB'}
    page = 1
    rates: dict[date, float] = {}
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
