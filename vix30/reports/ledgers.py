"""The public comparison CSV, ETF panels and independent HO panels."""
from html import escape

from ..files import write_csv
from ..markets import (
    CHART_MARKETS,
    COMPARISON_CSV,
    COVERAGE_MARKETS,
    ETF_MARKETS,
    ETF_PAGE,
    ETF_READINGS,
    HO_PAGE,
)
from .charts import FORUM, chart_panel, chart_scale, write_page

ETF_FIELDS = ('qvix_estimate_pct', 'status')
WIDE_FIELDS = ('trade_date', *(f'{m}_{v}' for v in ETF_FIELDS for m in ETF_MARKETS),
               *(f'{m}_missing_in_used_terms' for m in COVERAGE_MARKETS),
               *(f'{m}_legacy_vix30_pct' for m in ETF_MARKETS))

# Color follows the version, not the market, so every panel reads the same way.
VERSIONS = (('旧版', 'legacy_vix30_pct', '结算价 · 固定 30 天', 'var(--series-2)', 2.6),
            ('新版', 'qvix_estimate_pct', '收盘价 · 上交所换月', 'var(--series-1)', 1.6))


def comparison(ledgers):
    for day in sorted(set().union(*(ledgers[m] for m in ETF_MARKETS))):
        row = {'trade_date': day}
        for market in ETF_MARKETS:
            source = ledgers[market].get(day, {})
            for name in (*ETF_FIELDS, 'legacy_vix30_pct'):
                row[f'{market}_{name}'] = source.get(name, '')
            if market in COVERAGE_MARKETS:
                row[f'{market}_missing_in_used_terms'] = source.get('missing_in_used_terms', '')
        yield row


def write_etf_charts(path, market_rows, reference=None):
    # Old and new share one panel per ETF, so they share its sessions and scale, including any forum overlay.
    series = [(key, version, note, color, width, False) for version, key, note, color, width in VERSIONS]
    if reference is not None:
        series.append((*FORUM, True))
    fields = [curve[0] for curve in series]
    panels = []
    for market, name in CHART_MARKETS.items():
        rows = market_rows[market]
        panels.append(chart_panel(name, market, rows, series, chart_scale(rows, fields)))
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
    value_columns = [f'{m}_{key}' for m in ETF_MARKETS for key in ETF_READINGS]
    comparison_rows = (r for r in comparison(ledgers) if any(r[key] for key in value_columns))
    write_csv(directory / COMPARISON_CSV, WIDE_FIELDS, comparison_rows)
    write_etf_charts(directory / ETF_PAGE,
                     {m: [ledgers[m][d] for d in sorted(ledgers[m])] for m in CHART_MARKETS})
    ho = ledgers['ho']
    rows = [ho[d] for d in sorted(ho)]
    series = [('vix30_pct', '类 VIX', '方差互换 · 30 天', 'var(--series-1)', 1.6, False),
              ('near_atm_iv30_pct', '近 ATM IV', '平值隐含波动率', 'var(--series-2)', 1.6, True)]
    panel = chart_panel('上证50 股指期权', 'HO', rows, series, chart_scale(rows, [s[0] for s in series]))
    write_page(directory / HO_PAGE, '上证50：30 天隐含波动率',
               '<p>股指期权日结算价；无有效 30 天值时留空。点击图例可隐藏或显示某条曲线。</p>', [panel])
