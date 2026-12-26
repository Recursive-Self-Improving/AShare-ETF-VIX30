"""Tongdaxin ETF-option archives shared by Shanghai and Shenzhen."""
import argparse, math, os, shutil, struct, sys, time, zlib
from datetime import date, timedelta
from http.client import IncompleteRead
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.request import urlopen
from zipfile import BadZipFile, ZipFile
from ..files import temporary_output
from ..progress import detail

BAR = struct.Struct('<IffffIIf')  # Date, OHLC, volume, open interest, settlement.
REFRESH_SECONDS = 1800
DOWNLOAD_ATTEMPTS = 3
CACHE_HOME = Path(os.environ.get('XDG_CACHE_HOME', Path.home() / '.cache'))
TDX_ROOT = 'https://www.tdx.com.cn/products/data/data/vipdoc/'

def stamp(day: date) -> int: return day.year * 10000 + day.month * 100 + day.day
def as_date(day: int) -> date: return date(day // 10000, day // 100 % 100, day % 100)
def close_price(close: float) -> str: return f'{close:.4f}' if 0 < close < math.inf else ''

def prices(data):
    if len(data) % BAR.size: raise ValueError(f'Truncated Tongdaxin option data: {len(data)} bytes')
    for day, _, _, _, close, _, _, settle in BAR.iter_unpack(data):
        yield day, close, settle

def _receive_zip(response, tmp):
    headers = getattr(response, 'headers', {})
    expected = headers.get('Content-Length')
    try:
        with tmp.open('wb') as stream:
            shutil.copyfileobj(response, stream)
        # A sized HTTP read can end early without raising IncompleteRead.
        if expected and expected.isdecimal() and tmp.stat().st_size != int(expected):
            raise BadZipFile(f'expected {expected} bytes')
        with ZipFile(tmp) as archive:
            if not archive.infolist(): raise BadZipFile('Empty archive')
            if (bad := archive.testzip()) is not None:
                raise BadZipFile(f'Corrupt ZIP member: {bad}')
    except (BadZipFile, IncompleteRead, EOFError, zlib.error, RuntimeError) as error:
        status = getattr(response, 'status', '?')
        media = headers.get('Content-Type', 'unknown type')
        raise BadZipFile(f'HTTP {status}, {media}, {tmp.stat().st_size} bytes: {error}') from error

def download_zip(url, path, *, timeout):
    """Retry transient TDX ZIP and SZSE XLSX failures before replacing a good cache."""
    for attempt in range(1, DOWNLOAD_ATTEMPTS + 1):
        detail(f'下载并校验 {path.name}（第 {attempt}/{DOWNLOAD_ATTEMPTS} 次）')
        try:
            with temporary_output(path) as tmp, urlopen(url, timeout=timeout) as response:
                _receive_zip(response, tmp)
            return
        except (BadZipFile, URLError, TimeoutError, ConnectionError) as error:
            if isinstance(error, HTTPError):
                if error.code not in (408, 429, 500, 502, 503, 504): raise
                error.close()
            message = f'{path.name} ({attempt}/{DOWNLOAD_ATTEMPTS}): {error}'
            if attempt == DOWNLOAD_ATTEMPTS:
                if isinstance(error, BadZipFile): raise BadZipFile(message) from error
                raise
            print(f'{message}, retrying', file=sys.stderr)
            time.sleep(attempt)

def needs_refresh(path, latest, end):
    weekday_end = end - timedelta(days=max(0, end.weekday() - 4))
    return latest < weekday_end and time.time() - path.stat().st_mtime >= REFRESH_SECONDS

def archive_info(path, end, download, inspect, refresh=False):
    """Reuse the last good calendar only when a stale archive cannot be refreshed."""
    if refresh or not path.is_file(): download(path)
    latest, info = inspect(path)
    if not refresh and needs_refresh(path, latest, end):
        try:
            download(path)
        except OSError as error:
            print(f'Using cached TDX archive through {latest}: {error}', file=sys.stderr)
        else:
            return inspect(path)
    return latest, info

def chain_parser(description, markets=None):
    parser = argparse.ArgumentParser(description=description)
    if markets: parser.add_argument('etf', choices=markets)
    parser.add_argument('--start', required=True, type=date.fromisoformat)
    parser.add_argument('--end', required=True, type=date.fromisoformat)
    parser.add_argument('--out', required=True, type=Path, help='write XZ for a .xz suffix, otherwise gzip')
    return parser
