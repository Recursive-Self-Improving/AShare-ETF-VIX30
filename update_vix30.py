#!/usr/bin/env python3
"""Update yesterday (UTC), or backfill the inclusive --start/--end dates without dropping existing history."""
import argparse, csv, fcntl, os, sys
from contextlib import ExitStack
from datetime import date, datetime, timedelta, timezone
from lzma import LZMAError
from pathlib import Path
from tempfile import TemporaryDirectory
from zipfile import BadZipFile
import etf_vix30, ho_vix30
from vix30 import history, publication
from vix30.files import load_ledger, merge_slice, open_slice, text_record, write_ledger
from vix30.markets import LISTED, REPORTS, chain_name, coverage_path, ledger_name
from vix30.progress import DEFAULT_INTERVAL, Progress, detail
from vix30.publication import BUNDLE, ENTRIES as SOURCES
from vix30.reports.ledgers import write_reports

ROOT = Path(__file__).resolve().parent
__all__ = ['BUNDLE', 'LISTED', 'REPORTS', 'ROOT', 'SOURCES', 'build_bundle', 'coverage_path', 'ledger_name',
           'load_ledger', 'main', 'merge_market', 'merge_slice', 'open_slice', 'publish', 'rebuild_from_chains',
           'text_record', 'update', 'write_ledger', 'write_reports']

def merge_market(market, first, end, table, rates, cache, slices, stage):
    chain = slices / chain_name(market)
    incoming = (ho_vix30.fetch_days(first, end, rates, cache) if market == 'ho' else
                etf_vix30.fetch_days(market, first, end, rates, chain))
    return history.stage_market(ROOT, stage, market, first, end, table, incoming, chain)

def build_bundle(stage): publication.build_bundle(ROOT, stage, SOURCES)

def publish(stage, tables):
    detail('生成对照表和 HTML 图表')
    write_reports(stage, tables)
    detail('构建离线下载包')
    build_bundle(stage)
    detail('安装数据、报表和下载包')
    publication.install(ROOT, stage)

def rebuild_from_chains(stage, *, progress=None):
    progress = progress or Progress()
    with progress.stage('离线重算', '读取本地期权链'):
        tables = history.rebuild_ledgers(ROOT, stage)
    with progress.stage('发布', '生成报表和下载包'):
        publish(stage, tables)
    progress.log('已从本地期权链重算三只 ETF 的 QVIX 收盘估计、对照表、图表和下载包。')

def update(start, end, cache, stage, *, progress=None):
    progress = progress or Progress()
    start = max(start, min(LISTED.values()))
    if start > end or (start.weekday() >= 5 and start + timedelta(days=7 - start.weekday()) > end):
        progress.log('区间在上市前或只含周末；未改动文件。')
        return 0
    tables = {m: load_ledger(ROOT / ledger_name(m)) for m in LISTED}
    rates = history.historical_rates(tables, start, end)
    changed = False
    failures = []
    try:
        with progress.stage('1M Shibor', f'读取利率 {start}..{end}'):
            rates.update(ho_vix30.rates_by_day(start, end))
    except (OSError, ValueError, KeyError) as exc:
        failures.append('1M Shibor')
        progress.log(f'1M Shibor 来源失败，仅可用历史文件中同日的真实利率：{exc}', file=sys.stderr)
    if not rates:
        if failures:
            progress.log('没有可用的同日历史利率，历史文件未改动。', file=sys.stderr)
            return 1
        progress.log('区间内没有 1M Shibor 观测，不能计算；历史文件未改动。')
        return 0
    slices = stage / 'sources'
    slices.mkdir()
    for market, listed in LISTED.items():
        first = max(start, listed)
        if first > end: continue
        dest = stage / market
        dest.mkdir()
        try:
            with progress.stage(market.upper(), f'读取行情 {first}..{end}'):
                if not merge_market(market, first, end, tables[market], rates, cache, slices, dest):
                    continue
        except (OSError, ValueError, KeyError, BadZipFile, csv.Error, EOFError, LZMAError) as exc:
            failures.append(market.upper())
            progress.log(f'{market.upper()} 未发布，保留原历史：{exc}', file=sys.stderr)
            continue
        for path in dest.iterdir():
            path.replace(stage / path.name)
        changed = True
    if changed:
        try:
            with progress.stage('发布', '生成报表和下载包'):
                publish(stage, tables)
        except LZMAError as exc:
            # The bundle also reads unchanged markets. A bad archive must not veto healthy updates.
            publication.install(ROOT, stage, include_bundle=False)
            progress.log(f'已发布成功合并的市场和报表。期权链解压失败，下载包未更新：{exc}', file=sys.stderr)
            return 1
        result = '已合并逐日 CSV、期权链，重建 HTML 和下载包。'
    else:
        result = '无新取得的交易日；历史文件未改动。'
    if failures:
        progress.log(f'更新未全部成功（{"、".join(failures)}）。{result}', file=sys.stderr)
        return 1
    progress.log(result)
    return 0

def main():
    today = datetime.now(timezone.utc).date()
    cache = Path(os.environ.get('XDG_CACHE_HOME', Path.home() / '.cache')) / 'ashare-etf-vix' / 'ho'
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--start', type=date.fromisoformat, help='含此日；默认只算 --end 指定的一天')
    parser.add_argument('--end', type=date.fromisoformat, help='含此日；默认 UTC 昨天')
    parser.add_argument('--from-chains', action='store_true', help='离线重算仓库内三只 ETF 的全部历史，不抓取行情')
    parser.add_argument('--ho-cache', type=Path, default=cache, help='中金所月包和交易参数缓存路径')
    parser.add_argument('--progress-interval', type=int, default=DEFAULT_INTERVAL, metavar='秒',
                        help='长步骤的进度提示间隔（默认 %(default)s 秒，0 关闭定时提示）')
    parser.add_argument('-v', '--verbose', action='store_true', help='同时显示各步骤、HO 逐月明细和交易日状态统计')
    args = parser.parse_args()
    if args.from_chains and (args.start or args.end):
        parser.error('--from-chains 重算全部本地历史，不能与日期范围一起使用')
    end = args.end or today - timedelta(days=1)
    start = args.start or end
    if not start <= end <= today: parser.error('需要 start <= end <= UTC 今天')
    try:
        progress = Progress(args.progress_interval, args.verbose)
    except ValueError as exc:
        parser.error(str(exc))
    with ExitStack() as stack:
        lock = os.open(ROOT, os.O_RDONLY | os.O_DIRECTORY)
        stack.callback(os.close, lock)
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            parser.exit(1, '此仓库已有更新任务运行。\n')
        stage = Path(stack.enter_context(TemporaryDirectory(dir=ROOT, prefix='.vix30-')))
        if args.from_chains:
            rebuild_from_chains(stage, progress=progress)
            return 0
        args.ho_cache.mkdir(parents=True, exist_ok=True)
        return update(start, end, args.ho_cache, stage, progress=progress)

if __name__ == '__main__': sys.exit(main())
