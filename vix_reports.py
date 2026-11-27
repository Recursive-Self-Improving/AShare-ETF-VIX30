"""Rebuild the three-ETF comparison and standalone HO chart from the daily ledgers."""
import csv
import json
import math
from html import escape
from pathlib import Path


ETF_MARKETS = ('510050', '159915', '588000')
ETF_FIELDS = ('qvix_estimate_pct', 'status')
WIDE_FIELDS = ('trade_date', *(f'{m}_{v}' for v in ETF_FIELDS for m in ETF_MARKETS),
               '159915_missing_in_used_terms', *(f'{m}_legacy_vix30_pct' for m in ETF_MARKETS))

# Keep the published CSV column order; the dashboard has a different reading order.
CHART_MARKETS = {'510050': ('上证50ETF', '#379576'), '588000': ('科创50ETF', '#ca6928'),
                 '159915': ('创业板 ETF', '#2877a8')}
VERSIONS = (('旧版', 'legacy_vix30_pct', '结算价复算'), ('新版', 'qvix_estimate_pct', '收盘价复算'))


def comparison(ledgers):
    for day in sorted(set().union(*(ledgers[m] for m in ETF_MARKETS))):
        row = {'trade_date': day}
        for market in ETF_MARKETS:
            source = ledgers[market].get(day, {})
            for name in (*ETF_FIELDS, 'legacy_vix30_pct'):
                row[f'{market}_{name}'] = source.get(name, '')
        row['159915_missing_in_used_terms'] = ledgers['159915'].get(day, {}).get('missing_in_used_terms', '')
        yield row


def chart_scale(rows, keys):
    peak = max((float(v) for row in rows for key in keys
                if (v := row.get(key)) not in (None, '')), default=0)
    target = max(peak, 1) / 5
    scale = 10 ** math.floor(math.log10(target))
    step = next(n * scale for n in (1, 2, 5, 10) if n * scale >= target)
    return max(1, math.ceil(peak / step)) * step, step


def chart_panel(title, rows, series, scale):
    top, step = scale
    height = 184
    ticks, grid, lines, legend = [], [], [], []
    for i in range(round(top / step) + 1):
        y = height * (1 - i * step / top)
        ticks.append(f'<span class="tick" style="top:{100*y/height:.2f}%">{i*step:g}%</span>')
        grid.append(f'<path d="M0,{y:.2f}H1000"/>')
    if len(series) > 1:
        legend.append('<button type="button" data-series="all" aria-pressed="true">全部曲线</button>')
    for i, (_, label, color, dashed) in enumerate(series):
        dash = ' stroke-dasharray="4 3"' if dashed else ''
        lines.append(f'<path stroke="{color}"{dash}/>')
        key = (f'<i style="border-color:{color};border-top-style:{"dashed" if dashed else "solid"}"></i>'
               f'{escape(label)}')
        if len(series) > 1:
            legend.append(f'<button type="button" class="series-label" data-series="{i}" '
                          f'aria-pressed="false">{key}</button>')
        else:
            legend.append(f'<span class="series-label">{key}</span>')
    data = [[row['trade_date'], *(None if (v := row.get(k)) in (None, '') else float(v)
                                  for k, *_ in series)] for row in rows]
    payload = json.dumps({'top': top, 'rows': data}, separators=(',', ':')).replace('<', r'\u003c')
    has_values = any(row.get(key) not in (None, '') for row in rows for key, *_ in series)
    empty = '' if has_values else '<p class="empty">本区间暂无读数</p>'
    return f'''<section class="chart" aria-label="{escape(title)}"><h2>{escape(title)}</h2>
<div class="controls" role="group" aria-label="图表控制">{''.join(legend)}
<button type="button" class="reset" disabled>重置缩放</button></div>
<div class="plot">{''.join(ticks)}<svg viewBox="0 0 1000 {height}" preserveAspectRatio="none" role="img" aria-label="{escape(title)}，无值的交易日断线">
<g stroke="currentColor" opacity=".18">{''.join(grid)}</g><g class="series" stroke-width="1.7" stroke-linecap="round">{''.join(lines)}</g></svg>{empty}
<div class="selection" hidden></div><div class="crosshair" hidden></div><div class="tooltip" hidden></div></div>
<div class="axis"></div><script type="application/json" class="chart-data">{payload}</script></section>'''


STYLE = '''
:root{color-scheme:light dark}body{font:14px/1.5 system-ui,sans-serif;color:var(--foreground,#293847);margin:0}
@media(prefers-color-scheme:dark){body{color:var(--foreground,#e0e5ea)}}
h1{font-size:20px;margin:0 0 8px}h2{font-size:16px;margin:0 0 4px}.summary p{margin:4px 0}
.hint,.tick,.axis{font-size:12px;color:var(--muted-foreground,inherit)}.hint{margin:6px 0 14px}
.charts{display:grid;gap:18px}.chart{min-width:0;container-type:inline-size;border-top:1px solid GrayText;padding-top:8px}
@media(min-width:920px){.dashboard{grid-template-columns:repeat(3,minmax(0,1fr))}}
.controls{display:flex;flex-wrap:wrap;align-items:center;gap:4px;margin-bottom:14px}
button{font:inherit;color:inherit;background:transparent;border:1px solid GrayText;border-radius:4px;padding:2px 8px;cursor:pointer}
button[aria-pressed="true"]{background:Highlight;color:HighlightText}button:disabled{opacity:.5;cursor:default}
.series-label i{display:inline-block;width:18px;border:0;border-top-width:2px;margin:0 5px 3px 0}
.reset{margin-left:auto}.plot{position:relative;margin:0 4px 0 42px;height:184px;cursor:crosshair;touch-action:pan-y;user-select:none}
svg{display:block;width:100%;height:100%;overflow:visible}path{fill:none;vector-effect:non-scaling-stroke}
.tick{position:absolute;right:calc(100% + 5px);transform:translateY(-50%);pointer-events:none}
.axis{display:flex;justify-content:space-between;margin:6px 0 0 42px;gap:2px}
@container(max-width:440px){.axis span:not(:first-child):not(:last-child){display:none}}
.empty{position:absolute;inset:40% 0 auto;text-align:center;pointer-events:none}
.crosshair,.selection,.tooltip{position:absolute;pointer-events:none}.crosshair{inset-block:0;border-left:1px dashed currentColor}
.selection{inset-block:0;background:Highlight;opacity:.24}.tooltip{top:8px;max-width:100%;box-sizing:border-box;padding:5px 8px;
border:1px solid GrayText;border-radius:4px;background:Canvas;color:CanvasText;font-size:12px}
'''


def write_page(path, title, intro, panels):
    script = Path(__file__).with_name('vix_chart.js').read_text(encoding='utf-8')
    layout = 'charts dashboard' if len(panels) > 1 else 'charts'
    path.write_text(f'''<!doctype html><html lang="zh-CN"><head><meta charset="UTF-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><title>{escape(title)}</title>
<style>{STYLE}</style></head><body><main><h1>{escape(title)}</h1><div class="summary">{intro}</div>
<p class="hint">纵轴为年化百分比，横轴为交易日；缺值断线，不补值。横向拖动可缩放，悬停可看日期和读数。</p>
<div class="{layout}">{''.join(panels)}</div></main><noscript>此图表需要启用 JavaScript。</noscript>
<script>{script}</script></body></html>\n''', encoding='utf-8')


def write_etf_charts(path, market_rows, reference=None):
    # Each old/new pair uses the same sessions and scale, including any forum overlay.
    fields = [key for _, key, _ in VERSIONS]
    if reference is not None:
        fields.append('forum_close_pct')
    scales = {m: chart_scale(market_rows[m], fields) for m in CHART_MARKETS}
    panels = []
    for version, key, label in VERSIONS:
        for market, (name, color) in CHART_MARKETS.items():
            series = [(key, label, color, False)]
            if reference is not None:
                series.append(('forum_close_pct', '论坛收盘', 'currentColor', True))
            panels.append(chart_panel(f'{version} · {name}（{market}）', market_rows[market], series, scales[market]))
    intro = ('<p><strong>新旧版基本持平。</strong>截至 2026-11-18，只比较两版都能算、且论坛有收盘值的日期，'
             '上证50ETF 和创业板 ETF 的平均绝对误差略升，科创50ETF 略降，变化都不到 0.02 个波动率点。</p>'
             '<p><strong>新版的优点：</strong>用各 ETF 的期权收盘价，并按公开的上交所规则换月，计算依据更清楚。'
             '旧版用期权结算价估算固定 30 天波动率。</p>')
    if reference is None:
        intro += '<p>六图均为独立复算，不是论坛发布值。同一 ETF 的新旧图使用相同的初始坐标范围。</p>'
    else:
        intro += f'<p>实线为独立复算，虚线为同一 ETF 的论坛收盘（{escape(reference)}）。点击图例可单看一条曲线。</p>'
    write_page(path, '三只 ETF 波动率：旧版类 VIX 与新版 QVIX 估算', intro, panels)


def write_reports(directory, ledgers):
    value_columns = [f'{m}_{key}' for m in ETF_MARKETS for _, key, _ in VERSIONS]
    with (directory / 'three_markets_vix30.csv').open('w', encoding='utf-8-sig', newline='') as stream:
        writer = csv.DictWriter(stream, WIDE_FIELDS)
        writer.writeheader()
        writer.writerows(r for r in comparison(ledgers) if any(r[key] for key in value_columns))
    write_etf_charts(directory / 'three_markets_vix30.html',
                     {m: [ledgers[m][d] for d in sorted(ledgers[m])] for m in CHART_MARKETS})
    ho = ledgers['ho']
    rows = [ho[d] for d in sorted(ho)]
    series = [('vix30_pct', '类 VIX', '#2877a8', False), ('near_atm_iv30_pct', '近 ATM IV', '#ca6928', True)]
    panel = chart_panel('类 VIX 与近 ATM IV', rows, series, chart_scale(rows, [s[0] for s in series]))
    write_page(directory / 'ho_vix30.html', '上证50：30天隐含波动率',
               '<p>股指期权日结算价；无有效 30 天值时留空。点击图例可单看一条曲线。</p>', [panel])
