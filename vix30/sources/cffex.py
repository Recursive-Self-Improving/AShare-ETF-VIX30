"""CFFEX daily settlements, monthly archives and dated HO contract parameters."""
from __future__ import annotations

import csv
import io
import logging
import math
import re
from contextlib import nullcontext
from datetime import date, datetime, timedelta, timezone
from itertools import groupby
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import Request, urlopen
from zipfile import BadZipFile, ZipFile

from ..files import temporary_output
from ..markets import HO_LISTED

CFFEX = 'http://www.cffex.com.cn/sj'
HO = re.compile(r'HO(\d{4})-([CP])-(\d+(?:\.\d+)?)')
BEIJING = timezone(timedelta(hours=8))
LOG = logging.getLogger(__name__)


def get(url):
    with urlopen(Request(url, headers={'User-Agent': 'Mozilla/5.0'}), timeout=30) as response:
        # CFFEX redirects unpublished files to a branded error page with HTTP 200.
        if url.startswith(CFFEX + '/') and response.geturl().endswith('/error_page/error_404.html'):
            raise HTTPError(url, 404, 'CFFEX 文件未发布', response.headers, None)
        return response.read()


def monthly_zip(ym, cache, current_ym, get):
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
        _cache(path, raw)
    return archive


def contract_expiries(day, cache, get):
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
        _cache(path, raw)
    return dates


def chains(stream):
    rows = csv.reader(stream)
    header = [s.strip() for s in next(rows, [])]
    symbol, settle = header.index('合约代码'), header.index('今结算')
    books: dict[str, dict[float, dict[str, float]]] = {}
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


def day_chains(day, cache, archive, today, get):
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
        _cache(path, raw)
    return books


def first_weekday(start: date) -> date:
    start = max(start, HO_LISTED)
    if start.weekday() >= 5:
        start += timedelta(days=7 - start.weekday())
    return start


def _cache(path: Path, raw: bytes) -> None:
    with temporary_output(path) as tmp:
        tmp.write_bytes(raw)


def settlements(start, end, rates, cache, today, *, load_month, load_day):
    """Use known archive sessions even without rates. Do not invent sessions on holidays."""
    start, end = first_weekday(start), min(end, today)
    if end < start:
        return
    cache.mkdir(parents=True, exist_ok=True)
    current_ym = today.strftime('%Y%m')
    days = (start + timedelta(days=offset) for offset in range((end - start).days + 1))
    weekdays = (day for day in days if day.weekday() < 5)
    for ym, month_days in groupby(weekdays, key=lambda day: day.strftime('%Y%m')):
        LOG.info('HO %s：读取交易所结算及到期参数', ym)
        archive = None
        if ym < current_ym or (cache / f'{ym}.zip').exists():
            try:
                archive = load_month(ym, cache, current_ym)
            except (OSError, ValueError, BadZipFile) as exc:
                LOG.warning('CFFEX 月度结算 %s 无法读取，改查日结算: %s', ym, exc)
        with archive if archive is not None else nullcontext():
            members = set(archive.namelist()) if archive is not None else set()
            for day in month_days:
                known = f'{day:%Y%m%d}_1.csv' in members or (cache / f'settlement_{day:%Y%m%d}.csv').is_file()
                if not known and rates.get(day) is None:
                    continue
                try:
                    books = load_day(day, cache, archive, today)
                except HTTPError as exc:
                    if exc.code == 404 and rates.get(day) is None:
                        LOG.info('CFFEX 日结算 %s 未发布，交易日未确认', day)
                    else:
                        LOG.warning('CFFEX 日结算 %s 不可用: %s', day, exc)
                except (OSError, ValueError, csv.Error) as exc:
                    LOG.warning('CFFEX 日结算 %s 不可用: %s', day, exc)
                else:
                    yield day, books
