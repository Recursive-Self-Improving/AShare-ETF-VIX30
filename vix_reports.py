"""Rebuild the offline graphs and comparison CSV from the three per-market ledgers."""
import csv
import math


MARKETS = ('ho', '159915', '588000')
METRICS = ('vix30_pct', 'near_atm_iv30_pct')
WIDE_FIELDS = ('trade_date', *(f'{m}_{v}' for v in (*METRICS, 'status') for m in MARKETS),
               '159915_missing_in_used_terms')


def comparison(ledgers):
    for day in sorted(set().union(*(table.keys() for table in ledgers.values()))):
        row = {'trade_date': day}
        for market in MARKETS:
            source = ledgers[market].get(day, {})
            for name in (*METRICS, 'status'):
                row[f'{market}_{name}'] = source.get(name, '')
        row['159915_missing_in_used_terms'] = ledgers['159915'].get(day, {}).get('missing_in_used_terms', '')
        yield row


def chart(path, title, rows, series):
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
    for key, label, color, dashed in series:
        legend.append(f'<span><i style="border-color:{color};border-top-style:{"dashed" if dashed else "solid"}"></i>{label}</span>')
        points = []
        previous = False
        for i, row in enumerate(rows):
            if not row.get(key):
                previous = False
                continue
            x = 1000 * i / (len(rows) - 1) if len(rows) > 1 else 500
            y = height * (1 - float(row[key]) / top)
            # Zero-length segment + round cap draws even a lone valid session between two gaps.
            points.append(f'{"L" if previous else "M"}{x:.2f},{y:.2f}' + ('' if previous else 'h0'))
            previous = True
        dash = ' stroke-dasharray="4 3"' if dashed else ''
        lines.append(f'<path stroke="{color}"{dash} d="{"".join(points)}"/>')
    nlabels = min(4, len(rows))
    axis = ''.join('<span>' + rows[round(i*(len(rows)-1)/max(1,nlabels-1))]['trade_date'] + '</span>'
                   for i in range(nlabels))
    note = '期权日结算价 · 年化百分比 · 横轴按交易日排列；无有效30天值时断线，不补值。'
    if not peak:
        note = '本区间没有可计算的30天读数。' + note
    path.write_text(f'''<!doctype html><html lang="zh-CN"><head><meta charset="UTF-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><title>{title}</title>
<style>
:root{{color-scheme:light dark}}body{{font:14px/1.45 system-ui,sans-serif;color:var(--foreground,#293847);margin:0}}
@media(prefers-color-scheme:dark){{body{{color:var(--foreground,#e0e5ea)}}}}
h1{{font-size:18px;margin:0 0 6px}}.legend{{display:flex;flex-wrap:wrap;gap:4px 16px;margin-bottom:16px}}
i{{display:inline-block;width:18px;border:0;border-top-width:2px;margin:0 5px 3px 0}}
.plot{{position:relative;margin:0 4px 0 42px;height:{height}px}}svg{{width:100%;height:{height}px;overflow:visible}}
path{{fill:none;vector-effect:non-scaling-stroke}}.tick{{position:absolute;right:calc(100% + 5px);transform:translateY(-50%)}}
.tick,.axis,.note{{font-size:11px;color:var(--muted-foreground,inherit)}}.axis{{display:flex;justify-content:space-between;margin:8px 0 0 42px;gap:2px}}
.note{{font-size:12px;margin:6px 0 0}}
</style></head><body><h1>{title}</h1><div class="legend">{''.join(legend)}</div>
<div class="plot">{''.join(ticks)}<svg viewBox="0 0 1000 {height}" preserveAspectRatio="none" role="img" aria-label="{title}，无值的交易日断线">
<g stroke="currentColor" opacity=".18">{''.join(grid)}</g><g stroke-width="1.7" stroke-linecap="round">{''.join(lines)}</g></svg></div>
<div class="axis">{axis}</div><p class="note">{note}</p></body></html>\n''', encoding='utf-8')


def write_reports(directory, ledgers):
    rows = list(comparison(ledgers))
    with (directory / 'three_markets_vix30.csv').open('w', encoding='utf-8-sig', newline='') as stream:
        writer = csv.DictWriter(stream, WIDE_FIELDS)
        writer.writeheader()
        writer.writerows(r for r in rows if any(r[f'{m}_{v}'] for m in MARKETS for v in METRICS))
    chart(directory / 'three_markets_vix30.html', '三市场：30天类 VIX', rows,
          [('159915_vix30_pct', '创业板ETF（159915）', '#2877a8', False),
           ('588000_vix30_pct', '科创50ETF（588000）', '#ca6928', False),
           ('ho_vix30_pct', '上证50股指（HO）', '#379576', True)])
    ho = ledgers['ho']
    chart(directory / 'ho_vix30.html', '上证50：30天隐含波动率', [ho[day] for day in sorted(ho)],
          [('vix30_pct', '类 VIX', '#2877a8', False),
           ('near_atm_iv30_pct', '近 ATM IV', '#ca6928', True)])
