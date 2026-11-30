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
CHART_MARKETS = {'510050': '上证50ETF', '588000': '科创50ETF', '159915': '创业板 ETF'}
# Color follows the version, not the market, so every panel reads the same way.
VERSIONS = (('旧版', 'legacy_vix30_pct', '结算价 · 固定 30 天', 'var(--series-2)', 2.6),
            ('新版', 'qvix_estimate_pct', '收盘价 · 上交所换月', 'var(--series-1)', 1.6))
FORUM = ('forum_close_pct', '论坛收盘', '期权论坛', 'var(--text-secondary)', 1.2)
PLOT_HEIGHT = 240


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


def latest(rows, key):
    return next(((row['trade_date'], float(v)) for row in reversed(rows)
                 if (v := row.get(key)) not in (None, '')), None)


def chart_panel(title, code, rows, series, scale):
    """series: (key, name, note, color, width, dashed)."""
    top, step = scale
    ticks, grid, lines, legend, stats = [], [], [], [], []
    for i in range(round(top / step) + 1):
        y = PLOT_HEIGHT * (1 - i * step / top)
        ticks.append(f'<span class="tick" style="top:{100*y/PLOT_HEIGHT:.2f}%">{i*step:g}%</span>')
        grid.append(f'<path d="M0,{y:.2f}H1000"/>')
    toggles = len(series) > 1
    for i, (key, name, note, color, width, dashed) in enumerate(series):
        dash = ' stroke-dasharray="5 4"' if dashed else ''
        lines.append(f'<path style="stroke:{color}" stroke-width="{width}"{dash}/>')
        swatch = (f'<i style="border-top:{2 if width < 2 else 3}px {"dashed" if dashed else "solid"} {color}"></i>')
        body = f'{swatch}<span class="series-name">{escape(name)}</span><span class="series-note">{escape(note)}</span>'
        if toggles:
            legend.append(f'<button type="button" class="series-label" data-series="{i}" '
                          f'aria-pressed="true">{body}</button>')
        else:
            legend.append(f'<span class="series-label">{body}</span>')
        if key != FORUM[0]:
            reading = latest(rows, key)
            value = f'{reading[1]:.2f}<small>%</small>' if reading else '—'
            when = reading[0] if reading else '暂无读数'
            stats.append(f'<div class="stat"><span class="stat-label">{swatch}{escape(name)}</span>'
                         f'<span class="stat-value">{value}</span><span class="stat-date">{when}</span></div>')
    data = [[row['trade_date'], *(None if (v := row.get(s[0])) in (None, '') else float(v)
                                  for s in series)] for row in rows]
    payload = json.dumps({'top': top, 'rows': data}, separators=(',', ':')).replace('<', r'\u003c')
    has_values = any(row.get(s[0]) not in (None, '') for row in rows for s in series)
    empty = '' if has_values else '<p class="empty">本区间暂无读数</p>'
    tag = f'<span class="code">{escape(code)}</span>' if code else ''
    return f'''<section class="chart" aria-label="{escape(title)}">
<header class="chart-head"><h2>{escape(title)}{tag}</h2><div class="stats">{''.join(stats)}</div></header>
<div class="controls" role="group" aria-label="曲线开关">{''.join(legend)}
<button type="button" class="reset" disabled>重置缩放</button></div>
<div class="plot" tabindex="0" aria-label="{escape(title)}：方向键移动读数，拖动缩放">{''.join(ticks)}
<svg viewBox="0 0 1000 {PLOT_HEIGHT}" preserveAspectRatio="none" role="img" aria-label="{escape(title)}，无值的交易日断线">
<g class="grid">{''.join(grid)}</g><g class="series" stroke-linecap="round" stroke-linejoin="round">{''.join(lines)}</g></svg>{empty}
<div class="selection" hidden></div><div class="crosshair" hidden></div><div class="tooltip" hidden></div></div>
<div class="axis"></div><script type="application/json" class="chart-data">{payload}</script></section>'''


THEME_LIGHT = ('--surface-0:#f5f6f8;--surface-1:#ffffff;--border:#e1e4e8;--grid:#eceef1;--text-primary:#191919;'
               '--text-secondary:#666666;--accent-wash:#257de01f;--series-1:#257de0;--series-2:#f47230')
THEME_DARK = ('--surface-0:#111214;--surface-1:#191919;--border:#2e3135;--grid:#26282b;--text-primary:#efefef;'
              '--text-secondary:#9c9c9c;--accent-wash:#338ced2e;--series-1:#338ced;--series-2:#e76624')
STYLE = f'''
:root{{color-scheme:light;{THEME_LIGHT}}}
@media(prefers-color-scheme:dark){{:root:not([data-theme="light"]){{color-scheme:dark;{THEME_DARK}}}}}
:root[data-theme="dark"]{{color-scheme:dark;{THEME_DARK}}}
*{{box-sizing:border-box}}
body{{margin:0;background:var(--surface-0);color:var(--text-primary);
font:14px/1.6 system-ui,-apple-system,"PingFang SC","Microsoft YaHei",sans-serif;-webkit-font-smoothing:antialiased}}
main{{max-width:1180px;margin:0 auto;padding:32px 16px 48px}}
.masthead h1{{font-size:24px;line-height:1.3;margin:0 0 10px;letter-spacing:.01em}}
.summary{{max-width:78ch;color:var(--text-secondary)}}.summary p{{margin:4px 0}}.summary strong{{color:var(--text-primary)}}
.toolbar{{display:flex;flex-wrap:wrap;align-items:center;gap:8px 16px;margin:20px 0 16px}}
.hint{{font-size:12px;color:var(--text-secondary);margin:0}}
.ranges{{display:inline-flex;border:1px solid var(--border);border-radius:8px;background:var(--surface-1);padding:2px}}
button{{font:inherit;color:inherit;background:transparent;border:0;border-radius:6px;padding:3px 10px;cursor:pointer}}
button:focus-visible,.plot:focus-visible{{outline:2px solid var(--series-1);outline-offset:2px}}
.ranges button[aria-pressed="true"]{{background:var(--accent-wash);font-weight:600}}
.charts{{display:grid;gap:16px}}
.chart{{min-width:0;container-type:inline-size;background:var(--surface-1);border:1px solid var(--border);
border-radius:12px;padding:18px 20px 14px}}
.chart-head{{display:flex;flex-wrap:wrap;justify-content:space-between;align-items:flex-start;gap:8px 24px;margin-bottom:10px}}
h2{{font-size:17px;margin:0}}.code{{margin-left:8px;font-size:12px;font-weight:400;color:var(--text-secondary);
font-variant-numeric:tabular-nums}}
.stats{{display:flex;gap:24px}}.stat{{display:grid;justify-items:end;line-height:1.25}}
.stat-label,.stat-date{{font-size:12px;color:var(--text-secondary)}}
.stat-value{{font-size:22px;font-weight:600;font-variant-numeric:tabular-nums}}.stat-value small{{font-size:13px;font-weight:400;margin-left:1px}}
.controls{{display:flex;flex-wrap:wrap;align-items:center;gap:4px 6px;margin:0 0 12px -8px}}
.series-label{{display:inline-flex;align-items:center;gap:6px;padding:3px 8px;font-size:13px}}
.series-label i,.stat-label i{{display:inline-block;width:18px;margin-right:6px;vertical-align:middle}}
.series-label i{{margin:0}}.series-note{{color:var(--text-secondary);font-size:12px}}
button.series-label[aria-pressed="false"]{{opacity:.42}}button.series-label[aria-pressed="false"] .series-name{{text-decoration:line-through}}
.reset{{margin-left:auto;font-size:12px;color:var(--text-secondary);border:1px solid var(--border)}}.reset:disabled{{visibility:hidden}}
.plot{{position:relative;margin:0 2px 0 40px;height:{PLOT_HEIGHT}px;cursor:crosshair;touch-action:pan-y;user-select:none}}
svg{{display:block;width:100%;height:100%;overflow:visible}}path{{fill:none;vector-effect:non-scaling-stroke}}
.grid{{stroke:var(--grid);stroke-width:1}}
.tick{{position:absolute;right:calc(100% + 8px);transform:translateY(-50%);font-size:11px;color:var(--text-secondary);
font-variant-numeric:tabular-nums;pointer-events:none}}
.axis{{display:flex;justify-content:space-between;margin:8px 2px 0 40px;gap:2px;font-size:11px;color:var(--text-secondary);
font-variant-numeric:tabular-nums}}
@container(max-width:520px){{.axis span:not(:first-child):not(:last-child){{display:none}}.stats{{gap:16px}}.series-note{{display:none}}}}
.empty{{position:absolute;inset:40% 0 auto;text-align:center;color:var(--text-secondary);pointer-events:none;margin:0}}
.crosshair,.selection,.tooltip{{position:absolute;pointer-events:none}}
.crosshair{{inset-block:0;border-left:1px solid var(--text-secondary);opacity:.6}}
.selection{{inset-block:0;background:var(--accent-wash);border-inline:1px solid var(--series-1)}}
.tooltip{{top:6px;min-width:150px;max-width:100%;padding:8px 10px;border:1px solid var(--border);border-radius:8px;
background:var(--surface-1);color:var(--text-primary);font-size:12px;line-height:1.5;box-shadow:0 4px 14px #0000001f}}
.tooltip .date{{color:var(--text-secondary);margin-bottom:2px}}.tooltip .row{{display:flex;align-items:center;gap:6px}}
.tooltip .row i{{width:12px;flex:none}}.tooltip .row b{{font-size:13px;font-variant-numeric:tabular-nums}}
.tooltip .row span{{color:var(--text-secondary)}}.tooltip .diff{{margin-top:3px;padding-top:3px;border-top:1px solid var(--border);
color:var(--text-secondary)}}
footer{{margin-top:20px;font-size:12px;color:var(--text-secondary)}}footer a{{color:inherit}}
@media(max-width:600px){{main{{padding-top:20px}}.chart{{padding:14px 12px 10px}}.masthead h1{{font-size:20px}}
.stat-value{{font-size:18px}}}}
'''

RANGES = (('1', '近 1 年'), ('3', '近 3 年'), ('5', '近 5 年'), ('all', '全部'))


def write_page(path, title, intro, panels, footer=''):
    script = Path(__file__).with_name('vix_chart.js').read_text(encoding='utf-8')
    ranges = ''.join(f'<button type="button" data-range="{k}" aria-pressed="{str(k == "all").lower()}">{v}</button>'
                     for k, v in RANGES)
    note = f'<footer>{footer}</footer>' if footer else ''
    path.write_text(f'''<!doctype html><html lang="zh-CN"><head><meta charset="UTF-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><title>{escape(title)}</title>
<style>{STYLE}</style></head><body><main><header class="masthead"><h1>{escape(title)}</h1>
<div class="summary">{intro}</div></header>
<div class="toolbar"><div class="ranges" role="group" aria-label="时间范围">{ranges}</div>
<p class="hint">年化百分比，按交易日排列；缺值断线，不补值。在图上横向拖动可放大，悬停或用方向键查看读数。</p></div>
<div class="charts">{''.join(panels)}</div>{note}</main><noscript>此图表需要启用 JavaScript。</noscript>
<script>{script}</script></body></html>\n''', encoding='utf-8')


def write_etf_charts(path, market_rows, reference=None):
    # Old and new share one panel per ETF, so they share its sessions and scale, including any forum overlay.
    fields = [key for _, key, *_ in VERSIONS]
    if reference is not None:
        fields.append(FORUM[0])
    panels = []
    for market, name in CHART_MARKETS.items():
        rows = market_rows[market]
        series = [(key, version, note, color, width, False) for version, key, note, color, width in VERSIONS]
        if reference is not None:
            series.append((*FORUM, True))
        panels.append(chart_panel(name, market, rows, series, chart_scale(rows, fields)))
    intro = ('<p><strong>新旧版基本持平。</strong>截至 2026-11-18，只比较两版都能算、且论坛有收盘值的日期，'
             '上证50ETF 和创业板 ETF 的平均绝对误差略升，科创50ETF 略降，变化都不到 0.02 个波动率点。</p>'
             '<p><strong>新版</strong>用各 ETF 的期权收盘价，并按公开的上交所规则换月，计算依据更清楚；'
             '<strong>旧版</strong>用期权结算价估算严格固定 30 天的波动率。两线重合时只见蓝线压在橙线上。</p>')
    if reference is None:
        intro += '<p>两条曲线都是独立复算，不是论坛发布值。点击图例可隐藏或显示某一版本。</p>'
        footer = ('数据：<a href="three_markets_vix30.csv">three_markets_vix30.csv</a>（新旧两版逐日读数）· '
                  '另见：<a href="ho_vix30.html">上证50 股指期权（HO）</a>。')
    else:
        intro += f'<p>实线为独立复算，虚线为同一 ETF 的论坛收盘（{escape(reference)}）。点击图例可隐藏或显示某条曲线。</p>'
        footer = ''
    write_page(path, '三只 ETF 波动率：旧版与新版对照', intro, panels, footer)


def write_reports(directory, ledgers):
    value_columns = [f'{m}_{key}' for m in ETF_MARKETS for _, key, *_ in VERSIONS]
    with (directory / 'three_markets_vix30.csv').open('w', encoding='utf-8-sig', newline='') as stream:
        writer = csv.DictWriter(stream, WIDE_FIELDS)
        writer.writeheader()
        writer.writerows(r for r in comparison(ledgers) if any(r[key] for key in value_columns))
    write_etf_charts(directory / 'three_markets_vix30.html',
                     {m: [ledgers[m][d] for d in sorted(ledgers[m])] for m in CHART_MARKETS})
    ho = ledgers['ho']
    rows = [ho[d] for d in sorted(ho)]
    series = [('vix30_pct', '类 VIX', '方差互换 · 30 天', 'var(--series-1)', 1.6, False),
              ('near_atm_iv30_pct', '近 ATM IV', '平值隐含波动率', 'var(--series-2)', 1.6, True)]
    panel = chart_panel('上证50 股指期权', 'HO', rows, series, chart_scale(rows, [s[0] for s in series]))
    write_page(directory / 'ho_vix30.html', '上证50：30 天隐含波动率',
               '<p>股指期权日结算价；无有效 30 天值时留空。点击图例可隐藏或显示某条曲线。</p>', [panel])
