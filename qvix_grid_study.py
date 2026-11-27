#!/usr/bin/env python3
"""Run the fixed OptBBS closing-price experiment; stdout is an aggregate CSV, not a new index."""
import argparse
import csv
import hashlib
import math
import sys
from datetime import date, datetime
from functools import partial
from pathlib import Path
from urllib.request import urlopen

from etf_vix30 import listed_strips, read_chain, sessions
from fetch_chinext import coverage_path
from qvix import CLOSE, estimate, parity_forward
from qvix_compare import MARKETS, MIRROR_URL, load_mirror
from qvix_grid import study_strip, wing_widths

ROOT = Path(__file__).resolve().parent
HOLDOUT = date(2025, 12, 25)  # First session after the December monthly expiry, not a random split.
SHA256 = {'510050': '0830938a08e9da68e5f95619bf17da0517c79263eec5e3e2dc0840f7db2b66ef',
          '159915': '6ca66a259ad5f13ccaf5e05e5bb25aabe7b4619863accdbfe5ae2449d84ccffe',
          '588000': 'efdca62445bc108fc1efd970d329110705d59ec23c1652e839a66639a8cd84b0'}
# Ex-dates during the fixed reference window from fundf10.eastmoney.com/fhsp_<ETF>.html.
# 159915 and 588000 have no ex-dividend events in their option histories in this snapshot.
EX_DIV_50 = set(map(date.fromisoformat, ('2016-11-29', '2017-11-28', '2018-12-03', '2019-12-02',
                                        '2020-11-30', '2021-11-29', '2022-12-01', '2023-11-27',
                                        '2024-12-02', '2025-12-17')))
SLICES = ('all', 'ordinary', 'ex_div', 'added_strike', 'expiry_week', 'thin', 'wide')
SUMMARY = ('market', 'period', 'slice', 'experiment', 'method', 'published', 'valid', 'paired',
           'bias', 'mae', 'p95_abs', 'worst5_mean', 'within1_pct', 'within2_pct')
DETAIL = ('market', 'day', 'period', 'groups', 'wing_moves', 'published', 'native', 'grid01', 'black_wing')


def published_closes(market, directory):
    name = f'{MARKETS[market][1]}/observations.csv'
    if directory:
        data = (directory / name).read_bytes()
    else:
        with urlopen(f'{MIRROR_URL}/{name}', timeout=20) as response:
            data = response.read()
    if hashlib.sha256(data).hexdigest() != SHA256[market]:
        raise ValueError(f'{name}: does not match the pinned reference snapshot')
    return {date.fromisoformat(d): q[-1] for d, q in load_mirror(data.decode('utf-8-sig')).quotes.items()}


def active_terms(day, row):
    """Exclude the zero-weight short term when the second expiry is exactly 30 days away."""
    short, long = row.get('short_expiry'), row.get('long_expiry')
    if long and (long - day).days == 30:
        return (long,)
    return tuple(e for e in (short, long) if e)


def classify(day, market, books, prev, terms, rate):
    groups = {'all'}
    if market == '510050' and day in EX_DIV_50:
        groups.add('ex_div')
    if books and (min(books) - day).days <= 7:
        groups.add('expiry_week')  # Nearest listed expiry, not the already-rolled index front.
    comparable = bool(terms) and all(books[e] and prev.get(e) for e in terms)
    if any(prev.get(e) and books[e].keys() - prev[e].keys() for e in terms):
        groups.add('added_strike')  # Observed new K at a surviving expiry; not an exchange listing notice.
    if comparable and len(groups) == 1:
        groups.add('ordinary')
    widths = []
    for expiry in terms:
        book = books[expiry]
        growth = 1 + rate * (expiry - day).days / 36000
        strikes = sorted(book)
        _, fwd = parity_forward(book, strikes, growth)
        sides = wing_widths(book, strikes, fwd, growth) if fwd is not None else ()
        if not sides:
            return groups, None
        widths.extend(w for _, w in sides)
    width = min(widths, default=None)
    if width is not None:
        groups.add('thin' if width < 1 else 'wide')
    return groups, width


def score(errors):
    if not errors:
        return {}
    n = len(errors)
    absolute = sorted(map(abs, errors))
    top = math.ceil(n / 20)
    return dict(bias=math.fsum(errors) / n, mae=math.fsum(absolute) / n,
                p95_abs=absolute[math.ceil(.95 * n) - 1], worst5_mean=math.fsum(absolute[-top:]) / top,
                within1_pct=100 * sum(v <= 1 for v in absolute) / n,
                within2_pct=100 * sum(v <= 2 for v in absolute) / n)


def paired_rows(rows, a, b):
    return [r for r in rows if r.get(a) is not None and r.get(b) is not None]


def metrics(rows, method):
    return score([r[method] - r['published'] for r in rows])


def choose_wing_trial(development):
    common = paired_rows(development, 'native', 'grid01')
    a, b = metrics(common, 'native'), metrics(common, 'grid01')
    grid_ok = (bool(common) and b['mae'] < a['mae'] and b['p95_abs'] <= a['p95_abs'] and
               len(common) == sum(r['native'] is not None for r in development))
    base = 'grid01' if grid_ok else 'native'
    buckets = [[r for r in common if label in r['groups']] for label in ('thin', 'wide')]
    if any(len(rows) < 20 or len({(r['day'].year, r['day'].month) for r in rows}) < 2 for rows in buckets):
        return base, False
    thin, wide = (metrics(rows, base) for rows in buckets)
    return base, thin['mae'] > wide['mae'] and thin['bias'] < min(0, wide['bias'])


def market_inputs(market, lo, hi):
    chain = ROOT / f'{market}_chain.csv.gz'
    rates = sessions(ROOT / f'{market}_vix30_daily.csv', lo, hi)
    books, _ = read_chain(chain, lo, hi)
    if market == '159915':
        for day, strips in listed_strips(coverage_path(chain)).items():
            if lo <= day <= hi:
                for expiry in strips:
                    books.setdefault(day, {}).setdefault(expiry, {})
    return rates, books


def market_study(market, refs):
    rates, books = market_inputs(market, min(refs), max(refs))
    rows, prev = [], {}
    grid_strip = partial(study_strip, grid=True)
    for day in sorted(refs.keys() | rates.keys() | books.keys()):
        strips = books.get(day, {})
        if day in refs:
            stamp, rate = datetime.combine(day, CLOSE), rates.get(day)
            baseline = estimate(stamp, strips, rate)
            gridded = estimate(stamp, strips, rate, variance_strip=grid_strip)
            groups, width = classify(day, market, strips, prev, active_terms(day, baseline), rate)
            rows.append(dict(market=market, day=day, period='development' if day < HOLDOUT else 'holdout',
                             groups=groups, wing_moves=width, published=refs[day],
                             native=baseline.get('qvix_estimate_pct'), grid01=gridded.get('qvix_estimate_pct')))
        prev = strips  # Use previous session, not previous date with a valid reference close.
    base, run_wings = choose_wing_trial([r for r in rows if r['period'] == 'development'])
    trials = [('interior', 'native', 'grid01')]
    if run_wings:
        trials.append(('wings', base, 'black_wing'))
        candidate = partial(study_strip, grid=(base == 'grid01'), wings=True)
        for r in rows:
            if r['wing_moves'] is None or r[base] is None:
                continue  # Unknown coverage is not an observed wide strip.
            if 'wide' in r['groups']:
                r['black_wing'] = r[base]  # This candidate changes only narrow wings.
                continue
            day = r['day']
            r['black_wing'] = estimate(datetime.combine(day, CLOSE), books[day], rates[day],
                                       variance_strip=candidate).get('qvix_estimate_pct')
    return rows, trials


def summary(rows, trials):
    for period in ('development', 'holdout'):
        for group in SLICES:
            sample = [r for r in rows if r['period'] == period and group in r['groups']]
            for trial, a, b in trials:
                paired = paired_rows(sample, a, b)
                for method in (a, b):
                    yield dict(market=rows[0]['market'], period=period, slice=group, experiment=trial, method=method,
                               published=len(sample), valid=sum(r.get(method) is not None for r in sample),
                               paired=len(paired), **{k: f'{v:.5f}' for k, v in metrics(paired, method).items()})


def write_shadow(market):
    """Native plus the research wing candidate, on the ETF calendar even without published QVIX."""
    rates, books = market_inputs(market, date.min, date.max)
    method = partial(study_strip, wings=True)
    writer = csv.writer(sys.stdout, lineterminator='\n')
    writer.writerow(('market', 'trade_date', 'native_qvix_estimate_pct', 'black_wing_qvix_estimate_pct',
                     'native_status', 'black_wing_status'))
    for day in sorted(rates.keys() | books.keys()):
        args = datetime.combine(day, CLOSE), books.get(day, {}), rates.get(day)
        a = estimate(*args)
        b = estimate(*args, variance_strip=method)
        writer.writerow((market, day, a.get('qvix_estimate_pct'), b.get('qvix_estimate_pct'), a['status'], b['status']))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--mirror-dir', type=Path, help='offline qvix-group at the pinned SHA; verified by hash')
    parser.add_argument('--details', type=Path, help='new private per-date CSV (contains published data)')
    parser.add_argument('--shadow', choices=MARKETS, help='output local native and flat-wing closes; no OptBBS input')
    args = parser.parse_args()
    if args.shadow:
        if args.mirror_dir or args.details:
            parser.error('--shadow uses neither references nor comparison details')
        write_shadow(args.shadow)
        return
    results = []
    for market in MARKETS:
        results.append(market_study(market, published_closes(market, args.mirror_dir)))
    writer = csv.DictWriter(sys.stdout, SUMMARY, lineterminator='\n')
    writer.writeheader()
    for rows, trials in results:
        writer.writerows(summary(rows, trials))
    if args.details:
        with args.details.open('x', encoding='utf-8', newline='') as f:
            details = csv.DictWriter(f, DETAIL)
            details.writeheader()
            for rows, _ in results:
                details.writerows(dict(r, groups='|'.join(sorted(r['groups']))) for r in rows)


if __name__ == '__main__':
    main()
