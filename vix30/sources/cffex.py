"""CFFEX daily settlements, monthly archives and dated HO contract parameters."""
import csv, io, logging, math, re
from contextlib import nullcontext
from datetime import datetime, timedelta, timezone
from itertools import groupby
from urllib.error import HTTPError
from urllib.request import Request, urlopen
from zipfile import BadZipFile, ZipFile
from ..files import temporary_output
from ..markets import HO_LISTED
from ..progress import detail

CFFEX = 'http://www.cffex.com.cn/sj'
HO = re.compile(r'HO(\d{4})-([CP])-(\d+(?:\.\d+)?)')
BEIJING = timezone(timedelta(hours=8))
LOG = logging.getLogger(__name__)

def get(url):
    with urlopen(Request(url, headers={'User-Agent': 'Mozilla/5.0'}), timeout=30) as response:
        # Unpublished files redirect to an error page with HTTP 200.
        if url.startswith(CFFEX + '/') and response.geturl().endswith('/error_page/error_404.html'):
            raise HTTPError(url, 404, 'CFFEX 文件未发布', response.headers, None)
        return response.read()

def _load(path, url, get, parse, save=True):
    """Only keep validated final releases. The current month and day can change."""
    cached = path.exists()
    raw = path.read_bytes() if cached else get(url)
    result = parse(raw)
    if save and not cached:
        with temporary_output(path) as tmp:
            tmp.write_bytes(raw)
    return result

def monthly_zip(ym, cache, current_ym, get):
    path, url = cache / f'{ym}.zip', f'{CFFEX}/historysj/{ym}/zip/{ym}.zip'
    if path.exists(): return ZipFile(path)
    try:
        return _load(path, url, get, lambda data: ZipFile(io.BytesIO(data)), ym < current_ym)
    except BadZipFile as exc:
        raise ValueError(f'未取到月度 ZIP（可能尚未发布）: {url}') from exc

def _contracts(stream, field):
    rows = csv.reader(stream)
    if field == '最后交易日':  # Parameter sheets may have a preamble.
        header = next((r for r in rows if '合约代码' in r and field in r), [])
        if not header: raise ValueError('缺少 HO 交易参数表头')
    else:
        header = [s.strip() for s in next(rows, [])]
    symbol, column = header.index('合约代码'), header.index(field)
    for row in rows:
        if len(row) > symbol and (match := HO.fullmatch(row[symbol].strip())):
            if len(row) <= column: raise ValueError(f'{row[symbol]} 缺少{field}字段')
            yield match.groups(), row[column].strip()

def contract_expiries(day, cache, get):
    url = f'{CFFEX}/jycs/{day:%Y%m/%d/%Y%m%d}_1.csv'
    def parse(raw):
        dates = {}
        for (month, _, _), value in _contracts(io.StringIO(raw.decode('gb18030')), '最后交易日'):
            if month not in dates: dates[month] = datetime.strptime(value, '%Y%m%d').date()
        if not dates: raise ValueError(f'无 HO 到期日: {url}')
        return dates
    return _load(cache / f'params_{day:%Y%m%d}.csv', url, get, parse)

def chains(stream):
    books = {}
    for (month, cp, strike), value in _contracts(stream, '今结算'):
        pair = books.setdefault(month, {}).setdefault(float(strike), {})
        if value not in ('', '-', '--') and 0 < (price := float(value)) < math.inf:
            pair[cp] = price
    return books

def day_chains(day, cache, archive, today, get):
    if archive is not None:
        try:
            with archive.open(f'{day:%Y%m%d}_1.csv') as raw, io.TextIOWrapper(raw, encoding='gb18030', newline='') as f:
                return chains(f)
        except KeyError:
            pass  # The monthly ZIP can omit its last session.
        except (OSError, ValueError, BadZipFile, csv.Error) as exc:
            LOG.warning('CFFEX 月度结算 %s 无法读取，改查日结算: %s', day, exc)
    url = f'{CFFEX}/hqsj/rtj/{day:%Y%m/%d/%Y%m%d}_1.csv'
    return _load(cache / f'settlement_{day:%Y%m%d}.csv', url, get,
                 lambda raw: chains(io.StringIO(raw.decode('gb18030'), newline='')), day < today)

def first_weekday(start):
    start = max(start, HO_LISTED)
    return start if start.weekday() < 5 else start + timedelta(days=7 - start.weekday())

def settlements(start, end, rates, cache, today, *, load_month, load_day):
    start, end = first_weekday(start), min(end, today)
    if end < start: return
    cache.mkdir(parents=True, exist_ok=True)
    current = today.strftime('%Y%m')
    days = (start + timedelta(days=i) for i in range((end - start).days + 1))
    for ym, month in groupby((d for d in days if d.weekday() < 5), lambda d: d.strftime('%Y%m')):
        detail(f'{ym} 读取交易所结算及到期参数')
        archive = None
        if ym < current or (cache / f'{ym}.zip').exists():
            try:
                archive = load_month(ym, cache, current)
            except (OSError, ValueError, BadZipFile) as exc:
                LOG.warning('CFFEX 月度结算 %s 无法读取，改查日结算: %s', ym, exc)
        with archive or nullcontext():
            members = set(archive.namelist()) if archive else set()
            for day in month:
                known = f'{day:%Y%m%d}_1.csv' in members or (cache / f'settlement_{day:%Y%m%d}.csv').is_file()
                if not known and rates.get(day) is None: continue
                detail(f'读取 {day} 的结算及到期参数', periodic_only=True)
                try:
                    books = load_day(day, cache, archive, today)
                except (OSError, ValueError, csv.Error) as exc:
                    if isinstance(exc, HTTPError) and exc.code == 404 and rates.get(day) is None:
                        LOG.info('CFFEX 日结算 %s 未发布，交易日未确认', day)
                    else:
                        LOG.warning('CFFEX 日结算 %s 不可用: %s', day, exc)
                else:
                    yield day, books
