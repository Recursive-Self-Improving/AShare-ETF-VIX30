"""Rebuild the three-ETF comparison and standalone HO chart from the daily ledgers."""
import csv
import json
import math
from pathlib import Path


ETF_MARKETS = ('510050', '159915', '588000')
ETF_FIELDS = ('qvix_estimate_pct', 'status')
WIDE_FIELDS = ('trade_date', *(f'{m}_{v}' for v in ETF_FIELDS for m in ETF_MARKETS),
               '159915_missing_in_used_terms')


def comparison(ledgers):
    for day in sorted(set().union(*(ledgers[m] for m in ETF_MARKETS))):
        row = {'trade_date': day}
        for market in ETF_MARKETS:
            source = ledgers[market].get(day, {})
            for name in ETF_FIELDS:
                row[f'{market}_{name}'] = source.get(name, '')
        row['159915_missing_in_used_terms'] = ledgers['159915'].get(day, {}).get('missing_in_used_terms', '')
        yield row


def chart(path, title, rows, series, note):
    # The shared x-axis includes diagnostic sessions: a missing reading breaks its own line.
    peak = max((float(row[key]) for row in rows for key, *_ in series if row.get(key)), default=0)
    target = max(peak, 1) / 5
    scale = 10 ** math.floor(math.log10(target))
    step = next(n * scale for n in (1, 2, 5, 10) if n * scale >= target)
    top = max(1, math.ceil(peak / step)) * step
    height = 216
    ticks, grid, lines, legend = [], [], [], []
    for i in range(round(top / step) + 1):
        y = height * (1 - i * step / top)
        ticks.append(f'<span class="tick" style="top:{100*y/height:.2f}%">{i*step:g}%</span>')
        grid.append(f'<path d="M0,{y:.2f}H1000"/>')
    for i, (_, label, color, dashed) in enumerate(series):
        legend.append(f'<button type="button" data-series="{i}" aria-pressed="false">'
                      f'<i style="border-color:{color};border-top-style:{"dashed" if dashed else "solid"}"></i>'
                      f'{label}</button>')
        dash = ' stroke-dasharray="4 3"' if dashed else ''
        lines.append(f'<path stroke="{color}"{dash}/>')
    data = [[row['trade_date'], *(row.get(key) or None for key, *_ in series)] for row in rows]
    payload = json.dumps({'top': top, 'rows': data}, separators=(',', ':')).replace('<', r'\u003c')
    script = Path(__file__).with_name('vix_chart.js').read_text(encoding='utf-8')
    # The ETF reconstruction and the standalone settlement-based HO chart have different inputs.
    if not peak:
        note = '本区间没有可计算的读数。' + note
    path.write_text(f'''<!doctype html><html lang="zh-CN"><head><meta charset="UTF-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><title>{title}</title>
<style>
:root{{color-scheme:light dark}}body{{font:14px/1.45 system-ui,sans-serif;color:var(--foreground,#293847);margin:0}}
@media(prefers-color-scheme:dark){{body{{color:var(--foreground,#e0e5ea)}}}}
h1{{font-size:18px;margin:0 0 6px}}.controls{{display:flex;flex-wrap:wrap;gap:4px;margin-bottom:16px}}
button{{font:inherit;color:inherit;background:transparent;border:1px solid GrayText;border-radius:4px;padding:2px 8px;cursor:pointer}}
button[aria-pressed="true"]{{background:Highlight;color:HighlightText}}button:disabled{{opacity:.5;cursor:default}}
i{{display:inline-block;width:18px;border:0;border-top-width:2px;margin:0 5px 3px 0}}
.plot{{position:relative;margin:0 4px 0 42px;height:{height}px;cursor:crosshair;touch-action:pan-y;user-select:none}}
svg{{display:block;width:100%;height:100%;overflow:visible}}
path{{fill:none;vector-effect:non-scaling-stroke}}.tick{{position:absolute;right:calc(100% + 5px);transform:translateY(-50%);pointer-events:none}}
.tick,.axis,.note{{font-size:11px;color:var(--muted-foreground,inherit)}}.axis{{display:flex;justify-content:space-between;margin:8px 0 0 42px;gap:2px}}
.note{{font-size:12px;margin:6px 0 0}}
.crosshair,.selection,.tooltip{{position:absolute;pointer-events:none}}
.crosshair{{inset-block:0;border-left:1px dashed currentColor}}
.selection{{inset-block:0;background:Highlight;opacity:.24}}
.tooltip{{top:8px;max-width:100%;box-sizing:border-box;padding:5px 8px;border:1px solid GrayText;
border-radius:4px;background:Canvas;color:CanvasText;font-size:12px}}
</style></head><body><h1>{title}</h1>
<div class="controls" role="group" aria-label="图表控制">
<button type="button" data-series="all" aria-pressed="true">全部曲线</button>{''.join(legend)}
<button type="button" class="reset" disabled>重置缩放</button></div>
<div class="plot">{''.join(ticks)}<svg viewBox="0 0 1000 {height}" preserveAspectRatio="none" role="img" aria-label="{title}，无值的交易日断线">
<g stroke="currentColor" opacity=".18">{''.join(grid)}</g><g class="series" stroke-width="1.7" stroke-linecap="round">{''.join(lines)}</g></svg>
<div class="selection" hidden></div><div class="crosshair" hidden></div><div class="tooltip" hidden></div></div>
<div class="axis"></div><p class="note">{note}</p>
<p class="note">在图内横向拖动缩放日期区间；悬停查看日期和值；点击图例只显示该曲线。</p>
<noscript>此图表需要启用 JavaScript。</noscript>
<script type="application/json" id="chart-data">{payload}</script>
<script>{script}</script></body></html>\n''', encoding='utf-8')


def write_reports(directory, ledgers):
    rows = list(comparison(ledgers))
    with (directory / 'three_markets_vix30.csv').open('w', encoding='utf-8-sig', newline='') as stream:
        writer = csv.DictWriter(stream, WIDE_FIELDS)
        writer.writeheader()
        writer.writerows(r for r in rows if any(r[f'{m}_qvix_estimate_pct'] for m in ETF_MARKETS))
    chart(directory / 'three_markets_vix30.html', '三只 ETF：QVIX 收盘复算（非期权论坛发布值）', rows,
          [('159915_qvix_estimate_pct', '创业板 ETF（CYB）', '#2877a8', False),
           ('588000_qvix_estimate_pct', '科创50 ETF（KCB）', '#ca6928', False),
           ('510050_qvix_estimate_pct', '上证50 ETF（50ETF）', '#379576', True)],
          '标准期权收盘价估计 · 年化 % · 按上交所方案 7 天展期；近月超过 30 天时取近月。'
          '缺值断线；不是论坛原始行情，也不是盘中最高/最低。')
    ho = ledgers['ho']
    chart(directory / 'ho_vix30.html', '上证50：30天隐含波动率', [ho[day] for day in sorted(ho)],
          [('vix30_pct', '类 VIX', '#2877a8', False),
           ('near_atm_iv30_pct', '近 ATM IV', '#ca6928', True)],
          '期权日结算价 · 年化百分比 · 横轴按交易日排列；无有效30天值时断线，不补值。')
