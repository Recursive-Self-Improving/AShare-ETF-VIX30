"""Tongdaxin ETF-option archives shared by Shanghai and Shenzhen."""
import argparse, math, os, shutil, struct, sys, time
from datetime import date, timedelta
from pathlib import Path
from urllib.request import urlopen
from zipfile import ZipFile
from ..files import temporary_output

BAR = struct.Struct('<IffffIIf')  # Date, OHLC, volume, open interest, settlement.
REFRESH_SECONDS = 1800
CACHE_HOME = Path(os.environ.get('XDG_CACHE_HOME', Path.home() / '.cache'))
TDX_ROOT = 'https://www.tdx.com.cn/products/data/data/vipdoc/'

def stamp(day: date) -> int: return day.year * 10000 + day.month * 100 + day.day
def as_date(day: int) -> date: return date(day // 10000, day // 100 % 100, day % 100)
def close_price(close: float) -> str: return f'{close:.4f}' if 0 < close < math.inf else ''

def prices(data):
    if len(data) % BAR.size: raise ValueError(f'Truncated Tongdaxin option data: {len(data)} bytes')
    for day, _, _, _, close, _, _, settle in BAR.iter_unpack(data):
        yield day, close, settle

def download_zip(url, path, *, timeout):
    with temporary_output(path) as tmp:
        with urlopen(url, timeout=timeout) as response, tmp.open('wb') as stream:
            shutil.copyfileobj(response, stream)
        ZipFile(tmp).close()  # Validate the archive before replacing the cache.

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
