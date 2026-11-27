#!/usr/bin/env python3
"""Privately archive the rolling OptBBS CSVs. Date a tick only if a live update was witnessed."""
import argparse
import csv
import io
import json
import sys
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
from pathlib import Path
from urllib.request import urlopen

from qvix_compare import positive_number

FEEDS = {'510050': 'vix50', '159915': 'vixcyb', '588000': 'vixkcb'}
CST = timezone(timedelta(hours=8))
FRESH = timedelta(minutes=2)
SKEW = timedelta(seconds=5)


def capture(root, market):
    url = f'https://1.optbbs.com/d/csv/d/{FEEDS[market]}.csv'
    with urlopen(url, timeout=15) as response:
        body = response.read().decode('utf-8-sig')
        received = datetime.now(timezone.utc)
        record = dict(url=url, market=market, received=received.isoformat(),
                      last_modified=response.headers.get('Last-Modified'), csv=body)
    directory = root / market
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / (received.strftime('%Y%m%dT%H%M%S.%fZ') + '.json')  # Retrieval time, NOT trade date.
    with path.open('x', encoding='utf-8') as f:
        json.dump(record, f, ensure_ascii=False)
    return path


def fresh_snapshot(record):
    if not record['last_modified']:
        return None
    received = datetime.fromisoformat(record['received']).astimezone(CST)
    modified = parsedate_to_datetime(record['last_modified']).astimezone(CST)
    if received.date() != modified.date() or not -SKEW <= received - modified <= FRESH:
        return None
    rows = csv.reader(io.StringIO(record['csv']), strict=True)
    header = next(rows, [])
    if len(header) < 2 or header[0].lower() != 'time' or not header[1].lower().startswith('qvix'):
        raise ValueError('unexpected OptBBS minute CSV columns')
    points = {}
    for row in rows:
        if len(row) < 2 or (q := positive_number(row[1])) is None:
            continue  # The trailing blank chart axis is not a tick.
        clock = datetime.strptime(row[0].strip(), '%H:%M:%S').time()
        if (points and clock < next(reversed(points))) or (clock in points and q != points[clock]):
            return None
        points[clock] = q
    if not points:
        return None
    last = datetime.combine(received.date(), next(reversed(points)), CST)
    if not -SKEW <= modified - last <= FRESH or last > received + SKEW:
        return None
    return received, modified, points, last


def witnessed(records):
    previous = None
    for record in records:
        current = fresh_snapshot(record)
        if current is None:
            continue  # The feed can pause through the closing auction; never date these rows.
        if previous:
            r0, m0, ticks0, t0 = previous
            r1, m1, ticks1, t1 = current
            if (r0.date() == r1.date() and timedelta(0) < r1 - r0 <= timedelta(minutes=6) and
                    m0 < m1 and t0 <= r0 < t1 and ticks1.get(t0.time()) == ticks0[t0.time()]):
                yield t1.replace(tzinfo=None).isoformat(), ticks1[t1.time()]
        previous = current


def main():
    p = argparse.ArgumentParser(description=__doc__)
    sub = p.add_subparsers(dest='command', required=True)
    collect = sub.add_parser('capture', help='save one response per market, including its HTTP update time')
    collect.add_argument('directory', type=Path)
    replay = sub.add_parser('witness', help='emit timestamp,qvix only for ticks seen arriving between fresh captures')
    replay.add_argument('market', choices=FEEDS)
    replay.add_argument('directory', type=Path)
    args = p.parse_args()
    if args.command == 'capture':
        for market in FEEDS:
            print(capture(args.directory, market))
    else:
        files = sorted((args.directory / args.market).glob('*.json'))
        rows = (json.loads(path.read_text(encoding='utf-8')) for path in files)
        out = csv.writer(sys.stdout, lineterminator='\n')
        out.writerow(('timestamp', 'qvix'))
        out.writerows(witnessed(r for r in rows if r['market'] == args.market))


if __name__ == '__main__':
    main()
