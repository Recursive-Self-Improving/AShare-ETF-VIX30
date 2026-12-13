"""Reusable standalone HTML chart renderer. Dates with no value remain explicit JSON nulls."""
import json
import math
from html import escape
from pathlib import Path
from string import Template
from typing import NamedTuple

FORUM = ('forum_close_pct', '论坛收盘', '期权论坛', 'var(--text-secondary)', 1.2)
PLOT_HEIGHT = 240


THEME_LIGHT = ('--surface-0:#f5f6f8;--surface-1:#ffffff;--border:#e1e4e8;--grid:#eceef1;--text-primary:#191919;'
               '--text-secondary:#666666;--accent-wash:#257de01f;--series-1:#257de0;--series-2:#f47230')
THEME_DARK = ('--surface-0:#111214;--surface-1:#191919;--border:#2e3135;--grid:#26282b;--text-primary:#efefef;'
              '--text-secondary:#9c9c9c;--accent-wash:#338ced2e;--series-1:#338ced;--series-2:#e76624')
STYLE = Template(Path(__file__).with_name('chart.css.in').read_text(encoding='utf-8')).substitute(
    THEME_LIGHT=THEME_LIGHT, THEME_DARK=THEME_DARK, PLOT_HEIGHT=PLOT_HEIGHT,
)
RANGES = (('1', '近 1 年'), ('3', '近 3 年'), ('5', '近 5 年'), ('all', '全部'))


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


class Curve(NamedTuple):
    key: str
    name: str
    note: str
    color: str
    width: float
    dashed: bool = False

    def path(self) -> str:
        dash = ' stroke-dasharray="5 4"' if self.dashed else ''
        return f'<path style="stroke:{self.color}" stroke-width="{self.width}"{dash}/>'

    def swatch(self) -> str:
        border = 'dashed' if self.dashed else 'solid'
        return f'<i style="border-top:{2 if self.width < 2 else 3}px {border} {self.color}"></i>'

    def label(self, index: int, toggles: bool) -> str:
        body = (f'{self.swatch()}<span class="series-name">{escape(self.name)}</span>'
                f'<span class="series-note">{escape(self.note)}</span>')
        if not toggles:
            return f'<span class="series-label">{body}</span>'
        return (f'<button type="button" class="series-label" data-series="{index}" '
                f'aria-pressed="true">{body}</button>')

    def stat(self, rows) -> str:
        if self.key == FORUM[0]:
            return ''
        reading = latest(rows, self.key)
        value = f'{reading[1]:.2f}<small>%</small>' if reading else '—'
        when = escape(str(reading[0])) if reading else '暂无读数'
        return (f'<div class="stat"><span class="stat-label">{self.swatch()}{escape(self.name)}</span>'
                f'<span class="stat-value">{value}</span><span class="stat-date">{when}</span></div>')


def _grid(top: float, step: float) -> tuple[str, str]:
    ticks, grid = [], []
    for i in range(round(top / step) + 1):
        y = PLOT_HEIGHT * (1 - i * step / top)
        ticks.append(f'<span class="tick" style="top:{100*y/PLOT_HEIGHT:.2f}%">{i*step:g}%</span>')
        grid.append(f'<path d="M0,{y:.2f}H1000"/>')
    return ''.join(ticks), ''.join(grid)


def chart_panel(title, code, rows, series, scale):
    """Render a panel for (key, name, note, color, width, dashed) series."""
    top, step = scale
    ticks, grid = _grid(top, step)
    curves = [Curve(*spec) for spec in series]
    lines = ''.join(curve.path() for curve in curves)
    legend = ''.join(curve.label(i, len(curves) > 1) for i, curve in enumerate(curves))
    stats = ''.join(curve.stat(rows) for curve in curves)
    data = [[row['trade_date'], *(None if (v := row.get(c.key)) in (None, '') else float(v)
                                  for c in curves)] for row in rows]
    payload = json.dumps({'top': top, 'rows': data}, separators=(',', ':')).replace('<', r'\u003c')
    has_values = any(value is not None for row in data for value in row[1:])
    empty = '' if has_values else '<p class="empty">本区间暂无读数</p>'
    tag = f'<span class="code">{escape(code)}</span>' if code else ''
    return f'''<section class="chart" aria-label="{escape(title)}">
<header class="chart-head"><h2>{escape(title)}{tag}</h2><div class="stats">{stats}</div></header>
<div class="controls" role="group" aria-label="曲线开关">{legend}
<button type="button" class="reset" disabled>重置缩放</button></div>
<div class="plot" tabindex="0" aria-label="{escape(title)}：方向键移动读数，拖动缩放">{ticks}
<svg viewBox="0 0 1000 {PLOT_HEIGHT}" preserveAspectRatio="none" role="img" aria-label="{escape(title)}，无值的交易日断线">
<g class="grid">{grid}</g><g class="series" stroke-linecap="round" stroke-linejoin="round">{lines}</g></svg>{empty}
<div class="selection" hidden></div><div class="crosshair" hidden></div><div class="tooltip" hidden></div></div>
<div class="axis"></div><script type="application/json" class="chart-data">{payload}</script></section>'''


def write_page(path, title, intro, panels, footer=''):
    script = (Path(__file__).resolve().parents[2] / 'vix_chart.js').read_text(encoding='utf-8')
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
