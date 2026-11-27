#!/usr/bin/env python3
"""Compare dated intraday QVIX samples with OptBBS daily closes.

OptBBS https://1.optbbs.com/d/csv/d/vix50.csv (also vixcyb.csv,
vixkcb.csv) contains times but no trade dates; those rows remain unpaired.
For dated archives, provide a CSV with timestamp (ISO local date and time) and
qvix columns. Raw OptBBS files use Time and QVIX*. Daily input is k.csv, e.g.
https://raw.githubusercontent.com/Recursive-Self-Improving/AKShare-index_qvix_scope/2edfb348e99ac9f15faa398ea4548a3eeb9faa05/data/current/qvix-group/response-0.body
Example: python3 qvix_intraday_reference.py 510050 intraday.csv k.csv
No downloaded market data is saved or redistributed by this script.
"""
import argparse
import csv
from collections import Counter, defaultdict
from datetime import datetime, time
from pathlib import Path

from qvix_compare import MARKETS, load_raw, positive_number


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('market', choices=MARKETS)
    parser.add_argument('intraday', type=Path)
    parser.add_argument('daily', type=Path)
    args = parser.parse_args()
    daily = load_raw(args.daily.read_text(encoding='gbk'))[args.market]
    points = defaultdict(dict)
    conflicts = set()
    stats = Counter()
    with args.intraday.open(encoding='utf-8-sig', newline='') as source:
        rows = csv.reader(source, strict=True)
        header = next(rows)
        if len(header) < 2 or header[0].strip().lower() not in ('time', 'timestamp') or not header[1].strip().lower().startswith('qvix'):
            parser.error('expected Time/timestamp and QVIX columns')
        for row in rows:
            if len(row) < 2:
                stats['short_rows'] += 1
                continue
            value = positive_number(row[1].strip())
            if value is None:
                stats['empty_or_invalid'] += 1
                continue
            try:
                stamp = datetime.fromisoformat(row[0].strip())
                if stamp.tzinfo is not None:
                    raise ValueError('timezone must be local and naive')
            except ValueError:
                stats['undated_or_invalid_timestamp'] += 1
                continue
            day = stamp.date().isoformat()
            if stamp in points[day]:
                stats['duplicate_timestamps'] += 1
                if points[day][stamp] != value:
                    conflicts.add(day)
            points[day][stamp] = value
    errors = []
    print(f'market={args.market} diagnostics={dict(stats)} daily_duplicate_rows={daily.duplicate_rows}')
    for day, samples in sorted(points.items()):
        stamp = max(samples)
        if day in conflicts:
            print(f'{day} conflict: differing values at same timestamp; excluded')
        elif stamp.time() < time(15):
            print(f'{day} truncated: last={stamp.time()} (before 15:00); excluded')
        elif daily.close(day) is None:
            print(f'{day} daily_{daily.status.get(day, "absent")}: excluded')
        else:
            error = samples[stamp] - daily.close(day)
            errors.append(error)
            print(f'{day} last={stamp.time()} error={error:+.4f}')
    print(f'paired={len(errors)}' + (f' mean_error={sum(errors)/len(errors):+.4f} MAE={sum(map(abs, errors))/len(errors):.4f} max_abs={max(map(abs, errors)):.4f}' if errors else ''))


if __name__ == '__main__':
    main()
