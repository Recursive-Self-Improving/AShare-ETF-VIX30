'use strict';

// Every panel shares the page-level time range; drag zoom and series toggles stay per panel.
const charts = [];

function rangeStart(rows, years) {
    if (years === 'all' || !rows.length) return 0;
    const end = new Date(`${rows[rows.length - 1][0]}T00:00:00Z`);
    end.setUTCFullYear(end.getUTCFullYear() - Number(years));
    const cutoff = end.toISOString().slice(0, 10);
    const index = rows.findIndex(row => row[0] > cutoff);
    return index < 0 ? 0 : index;
}

// Mirrors vix_reports.chart_scale: about five 1/2/5 steps from zero to the visible peak.
function niceScale(peak) {
    const target = Math.max(peak, 1) / 5;
    const scale = 10 ** Math.floor(Math.log10(target));
    const step = [1, 2, 5, 10].map(n => n * scale).find(n => n >= target);
    return {top: Math.max(1, Math.ceil(peak / step)) * step, step};
}

function mountChart(panel) {
    const {top: fullTop, rows} = JSON.parse(panel.querySelector('.chart-data').textContent);
    const plot = panel.querySelector('.plot');
    const svg = plot.querySelector('svg');
    const {width, height} = svg.viewBox.baseVal;
    const paths = [...svg.querySelectorAll('.series path')];
    const buttons = [...panel.querySelectorAll('[data-series]')];
    const reset = panel.querySelector('.reset');
    const axis = panel.querySelector('.axis');
    const selection = plot.querySelector('.selection');
    const crosshair = plot.querySelector('.crosshair');
    const tooltip = plot.querySelector('.tooltip');
    const names = [...panel.querySelectorAll('.series-label .series-name')].map(label => label.textContent);
    const colors = paths.map(path => path.style.stroke);
    const dashed = paths.map(path => path.hasAttribute('stroke-dasharray'));
    const visible = paths.map(() => true);
    const last = rows.length - 1;
    let baseFirst = 0;
    let firstDay = 0;
    let lastDay = last;
    let focusDay = null;
    let drag = null;
    let ceiling = fullTop;
    const grid = svg.querySelector('.grid');

    function fraction(day) {
        return firstDay === lastDay ? 0.5 : (day - firstDay) / (lastDay - firstDay);
    }

    function dayAt(x, plotWidth) {
        return firstDay + Math.round(x / plotWidth * (lastDay - firstDay));
    }

    function renderScale() {
        let peak = 0;
        for (let day = firstDay; day <= lastDay; day++) {
            rows[day].forEach((value, series) => {
                if (series && visible[series - 1] && value !== null && value > peak) peak = value;
            });
        }
        const {top, step} = peak ? niceScale(peak) : {top: fullTop, step: fullTop};
        ceiling = top;
        plot.querySelectorAll('.tick').forEach(tick => tick.remove());
        const lines = [];
        for (let i = 0; i <= Math.round(top / step); i++) {
            const y = height * (1 - i * step / top);
            const tick = document.createElement('span');
            tick.className = 'tick';
            tick.style.top = `${(100 * y / height).toFixed(2)}%`;
            tick.textContent = `${+(i * step).toFixed(6)}%`;
            plot.prepend(tick);
            lines.push(`M0,${y.toFixed(2)}H${width}`);
        }
        grid.replaceChildren(...lines.map(d => {
            const path = document.createElementNS('http://www.w3.org/2000/svg', 'path');
            path.setAttribute('d', d);
            return path;
        }));
    }

    function renderRange() {
        renderScale();
        paths.forEach((path, series) => {
            let d = '';
            let previous = false;
            for (let day = firstDay; day <= lastDay; day++) {
                const value = rows[day][series + 1];
                if (value === null) {
                    previous = false;
                    continue;
                }
                const x = (fraction(day) * width).toFixed(2);
                const y = ((1 - value / ceiling) * height).toFixed(2);
                // A zero-length segment with a round cap keeps isolated readings visible.
                d += previous ? `L${x},${y}` : `M${x},${y}h0`;
                previous = true;
            }
            path.setAttribute('d', d);
        });

        axis.replaceChildren();
        const tickCount = Math.min(5, lastDay - firstDay + 1);
        for (let i = 0; i < tickCount; i++) {
            const tick = document.createElement('span');
            const day = firstDay + Math.round(i * (lastDay - firstDay) / Math.max(1, tickCount - 1));
            tick.textContent = rows[day][0];
            axis.append(tick);
        }
        reset.disabled = firstDay === baseFirst && lastDay === last;
    }

    function hideHover() {
        crosshair.hidden = tooltip.hidden = true;
    }

    function swatch(series) {
        const key = document.createElement('i');
        key.style.borderTop = `2px ${dashed[series] ? 'dashed' : 'solid'} ${colors[series]}`;
        return key;
    }

    function showDay(day) {
        if (last < 0) return;
        const plotWidth = plot.getBoundingClientRect().width;
        if (!plotWidth) return;
        focusDay = day;
        const [date, ...values] = rows[day];
        const heading = document.createElement('div');
        heading.className = 'date';
        heading.textContent = date;
        tooltip.replaceChildren(heading);
        values.forEach((value, series) => {
            if (!visible[series]) return;
            const line = document.createElement('div');
            line.className = 'row';
            const number = document.createElement('b');
            number.textContent = value === null ? '—' : `${value.toFixed(2)}%`;
            const label = document.createElement('span');
            label.textContent = names[series];
            line.append(swatch(series), number, label);
            tooltip.append(line);
        });
        // The first two series of an ETF panel are the old and new estimates.
        if (values.length > 1 && visible[0] && visible[1] && values[0] !== null && values[1] !== null) {
            const diff = document.createElement('div');
            diff.className = 'diff';
            const delta = values[1] - values[0];
            diff.textContent = `${names[1]} − ${names[0]}：${delta >= 0 ? '+' : ''}${delta.toFixed(2)} 点`;
            tooltip.append(diff);
        }
        const px = fraction(day) * plotWidth;
        crosshair.style.left = `${px}px`;
        crosshair.hidden = tooltip.hidden = false;
        tooltip.style.left = '0px';
        const tipWidth = tooltip.offsetWidth;
        const left = px + tipWidth + 12 <= plotWidth ? px + 12 : px - tipWidth - 12;
        tooltip.style.left = `${Math.max(0, left)}px`;
    }

    function pointerX(event, rect) {
        return Math.max(0, Math.min(rect.width, event.clientX - rect.left));
    }

    function clearDrag() {
        drag = null;
        selection.hidden = true;
    }

    function setWindow(first, lastIndex) {
        firstDay = first;
        lastDay = lastIndex;
        hideHover();
        renderRange();
    }

    plot.addEventListener('pointerdown', event => {
        if (event.button !== 0 || drag || firstDay >= lastDay) return;
        const rect = plot.getBoundingClientRect();
        if (!rect.width) return;
        drag = {id: event.pointerId, start: pointerX(event, rect)};
        plot.setPointerCapture(event.pointerId);
        hideHover();
    });

    plot.addEventListener('pointermove', event => {
        const rect = plot.getBoundingClientRect();
        const x = pointerX(event, rect);
        if (!drag) {
            if (rect.width) showDay(dayAt(x, rect.width));
        } else if (event.pointerId === drag.id) {
            selection.style.left = `${Math.min(x, drag.start)}px`;
            selection.style.width = `${Math.abs(x - drag.start)}px`;
            selection.hidden = false;
        }
    });

    plot.addEventListener('pointerup', event => {
        if (event.pointerId !== drag?.id) return;
        const rect = plot.getBoundingClientRect();
        const x = pointerX(event, rect);
        if (rect.width && Math.abs(x - drag.start) >= 6) {
            setWindow(dayAt(Math.min(x, drag.start), rect.width), dayAt(Math.max(x, drag.start), rect.width));
        }
        clearDrag();
        if (event.pointerType === 'mouse' && event.clientX >= rect.left &&
            event.clientX <= rect.right && event.clientY >= rect.top && event.clientY <= rect.bottom) {
            showDay(dayAt(x, rect.width));
        }
    });

    plot.addEventListener('lostpointercapture', event => {
        if (event.pointerId === drag?.id) clearDrag();
    });
    plot.addEventListener('pointerleave', hideHover);

    plot.addEventListener('keydown', event => {
        if (last < 0) return;
        const step = event.shiftKey ? 20 : 1;
        let day = focusDay ?? lastDay;
        if (event.key === 'ArrowLeft') day -= step;
        else if (event.key === 'ArrowRight') day += step;
        else if (event.key === 'Home') day = firstDay;
        else if (event.key === 'End') day = lastDay;
        else if (event.key === 'Escape') return hideHover();
        else return;
        event.preventDefault();
        showDay(Math.max(firstDay, Math.min(lastDay, day)));
    });
    plot.addEventListener('focus', () => showDay(Math.max(firstDay, Math.min(lastDay, focusDay ?? lastDay))));
    plot.addEventListener('blur', hideHover);

    buttons.forEach(button => button.addEventListener('click', () => {
        const series = Number(button.dataset.series);
        // Keep at least one curve on screen.
        if (visible[series] && visible.filter(Boolean).length === 1) return;
        visible[series] = !visible[series];
        button.setAttribute('aria-pressed', String(visible[series]));
        paths[series].style.display = visible[series] ? '' : 'none';
        hideHover();
        renderRange();
    }));

    reset.addEventListener('click', () => setWindow(baseFirst, last));

    charts.push(years => {
        baseFirst = rangeStart(rows, years);
        setWindow(baseFirst, last);
    });
    renderRange();
}

document.querySelectorAll('.chart').forEach(mountChart);

const rangeButtons = document.querySelectorAll('[data-range]');
rangeButtons.forEach(button => button.addEventListener('click', () => {
    rangeButtons.forEach(item => item.setAttribute('aria-pressed', String(item === button)));
    charts.forEach(apply => apply(button.dataset.range));
}));
