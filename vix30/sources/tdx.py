"""Tongdaxin ETF-option archives shared by Shanghai and Shenzhen."""
import math
import shutil
import struct
import time
from collections.abc import Iterator
from datetime import date, timedelta
from pathlib import Path
from urllib.request import urlopen
from zipfile import ZipFile

from ..files import temporary_output

# Date, O/H/L/C, volume, open interest, settlement. In particular close and
# settlement occupy different float slots (offsets 16 and 28) in a 32-byte bar.
BAR = struct.Struct('<IffffIIf')
REFRESH_SECONDS = 1800


def stamp(day: date) -> int:
    return day.year * 10000 + day.month * 100 + day.day


def as_date(day: int) -> date:
    return date(day // 10000, day // 100 % 100, day % 100)


def prices(data: bytes) -> Iterator[tuple[int, float, float]]:
    """Yield date code, close and settlement. Exchange-specific validation follows."""
    if len(data) % BAR.size:
        raise ValueError(f'Truncated Tongdaxin option data: {len(data)} bytes')
    for day, _, _, _, close, _, _, settle in BAR.iter_unpack(data):
        yield day, close, settle


def close_price(close: float) -> str:
    return f'{close:.4f}' if math.isfinite(close) and close > 0 else ''


def download_zip(url: str, path: Path, *, timeout: int) -> None:
    # SZSE listings are XLSX (also ZIP archives). Check the container before
    # replacing an existing cached download, even after an HTTP 200 response.
    with temporary_output(path) as tmp:
        with urlopen(url, timeout=timeout) as response, tmp.open('wb') as stream:
            shutil.copyfileobj(response, stream)
        with ZipFile(tmp):
            pass


def needs_refresh(path: Path, latest: date, end: date) -> bool:
    weekday_end = end - timedelta(days=max(0, end.weekday() - 4))
    return latest < weekday_end and time.time() - path.stat().st_mtime >= REFRESH_SECONDS
