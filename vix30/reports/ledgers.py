"""The public comparison CSV, ETF panels and independent HO panels."""
from html import escape

from ..files import write_csv
from ..markets import CHART_MARKETS, COMPARISON_CSV, COVERAGE_MARKETS, ETF_MARKETS, ETF_PAGE, ETF_READINGS, HO_PAGE
from .charts import FORUM, chart_panel, chart_scale, write_page

ETF_FIELDS = ('qvix_estimate_pct', 'status')
COLUMNS = {f'{market}_{field}': (market, field)
           for field in (*ETF_FIELDS, 'missing_in_used_terms', 'legacy_vix30_pct')
           for market in (COVERAGE_MARKETS if field == 'missing_in_used_terms' else ETF_MARKETS)}
WIDE_FIELDS = ('trade_date', *COLUMNS)

# Color follows the version, not the market, so every panel reads the same way.
VERSIONS = (('旧版', 'legacy_vix30_pct', '结算价 · 固定 30 天', 'var(--series-2)', 2.6),
            ('新版', 'qvix_estimate_pct', '收盘价 · 上交所换月', 'var(--series-1)', 1.6))

def comparison(ledgers):
    for day in sorted(set().union(*(ledgers[m] for m in ETF_MARKETS))):
        yield {'trade_date': day, **{name: ledgers[m].get(day, {}).get(field, '')
                                     for name, (m, field) in COLUMNS.items()}}

def _panel(title, code, rows, series):
    scale = chart_scale(rows, [spec[0] for spec in series])
    return chart_panel(title, code, rows, series, scale)

def write_etf_charts(path, market_rows, reference=None):
    series = [(key, version, note, color, width, False) for version, key, note, color, width in VERSIONS]
    if reference is not None: series.append((*FORUM, True))
    panels = [_panel(name, code, market_rows[code], series) for code, name in CHART_MARKETS.items()]
    intro = ('<p><strong>新旧版基本持平。</strong>截至 2026-11-18，只比较两版都能算、且论坛有收盘值的日期，'
             '上证50ETF 和创业板 ETF 的平均绝对误差略升，科创50ETF 略降，变化都不到 0.02 个波动率点。</p>'
             '<p><strong>新版</strong>用各 ETF 的期权收盘价，并按公开的上交所规则换月，计算依据更清楚；'
             '<strong>旧版</strong>用期权结算价估算严格固定 30 天的波动率。两线重合时只见蓝线压在橙线上。</p>')
    if reference is None:
        intro += '<p>两条曲线都是独立复算，不是论坛发布值。点击图例可隐藏或显示某一版本。</p>'
        footer = (f'数据：<a href="{COMPARISON_CSV}">{COMPARISON_CSV}</a>（新旧两版逐日读数）· '
                  f'另见：<a href="{HO_PAGE}">上证50 股指期权（HO）</a>。')
    else:
        intro += f'<p>实线为独立复算，虚线为同一 ETF 的论坛收盘（{escape(reference)}）。点击图例可隐藏或显示某条曲线。</p>'
        footer = ''
    write_page(path, '三只 ETF 波动率：旧版与新版对照', intro, panels, footer)

def write_reports(directory, ledgers):
    value_columns = [name for name, (_, field) in COLUMNS.items() if field in ETF_READINGS]
    comparison_rows = (r for r in comparison(ledgers) if any(r[key] for key in value_columns))
    write_csv(directory / COMPARISON_CSV, WIDE_FIELDS, comparison_rows)
    ordered = {m: [table[d] for d in sorted(table)] for m, table in ledgers.items()}
    write_etf_charts(directory / ETF_PAGE, ordered)
    series = [('vix30_pct', '类 VIX', '方差互换 · 30 天', 'var(--series-1)', 1.6, False),
              ('near_atm_iv30_pct', '近 ATM IV', '平值隐含波动率', 'var(--series-2)', 1.6, True)]
    panel = _panel('上证50 股指期权', 'HO', ordered['ho'], series)
    write_page(directory / HO_PAGE, '上证50：30 天隐含波动率',
               '<p>股指期权日结算价；无有效 30 天值时留空。点击图例可隐藏或显示某条曲线。</p>', [panel])
