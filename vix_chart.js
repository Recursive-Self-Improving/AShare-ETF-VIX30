'use strict';

function rangeStart(rows, years) {
    if (years === 'all' || !rows.length) return 0;
    const end = new Date(`${rows[rows.length - 1][0]}T00:00:00Z`);
    end.setUTCFullYear(end.getUTCFullYear() - Number(years));
    const cutoff = end.toISOString().slice(0, 10);
    return Math.max(0, rows.findIndex(row => row[0] > cutoff));
}

// Mirror vix_reports.chart_scale for the visible series and time window.
function niceScale(peak) {
    const target = Math.max(peak, 1) / 5;
    const scale = 10 ** Math.floor(Math.log10(target));
    const step = [1, 2, 5, 10].map(n => n * scale).find(n => n >= target);
    return {top: Math.max(1, Math.ceil(peak / step)) * step, step};
}

function element(tag, textContent = '', className = '') {
    return Object.assign(document.createElement(tag), {textContent, className});
}

function mountChart(panel) {
    const one = selector => panel.querySelector(selector);
    const {top: fullTop, rows} = JSON.parse(one('.chart-data').textContent);
    const plot = one('.plot'), grid = one('.grid'), reset = one('.reset');
    const selection = one('.selection'), crosshair = one('.crosshair'), tooltip = one('.tooltip');
    const {width, height} = one('svg').viewBox.baseVal;
    const paths = [...panel.querySelectorAll('.series path')];
    const names = [...panel.querySelectorAll('.series-name')].map(label => label.textContent);
    const visible = paths.map(() => true);
    const last = rows.length - 1;
    let base = 0, first = 0, end = last, focusDay = null, drag = null;
    const fraction = day => first === end ? 0.5 : (day - first) / (end - first);
    const dayAt = (x, size) => first + Math.round(x / size * (end - first));
    const hide = () => { crosshair.hidden = tooltip.hidden = true; };

    function draw(start = first, finish = end) {
        [first, end] = [start, finish];
        hide();
        const windowRows = rows.slice(first, end + 1);
        let peak = 0;
        for (const row of windowRows) {
            visible.forEach((on, i) => { if (on && row[i + 1] > peak) peak = row[i + 1]; });
        }
        const {top, step} = peak ? niceScale(peak) : {top: fullTop, step: fullTop};
        plot.querySelectorAll('.tick').forEach(t => t.remove());
        grid.replaceChildren();
        for (let i = 0; i <= Math.round(top / step); i++) {
            const y = height * (1 - i * step / top);
            const tick = element('span', `${+(i * step).toFixed(6)}%`, 'tick');
            tick.style.top = `${(100 * y / height).toFixed(2)}%`;
            plot.prepend(tick);
            const line = document.createElementNS(grid.namespaceURI, 'path');
            line.setAttribute('d', `M0,${y.toFixed(2)}H${width}`);
            grid.append(line);
        }
        paths.forEach((path, i) => {
            path.setAttribute('d', windowRows.map((row, j) => {
                const value = row[i + 1];
                if (value === null) return '';
                const x = (fraction(first + j) * width).toFixed(2);
                const y = ((1 - value / top) * height).toFixed(2);
                // A zero-length segment with a round cap keeps isolated readings visible.
                return j && windowRows[j - 1][i + 1] !== null ? `L${x},${y}` : `M${x},${y}h0`;
            }).join(''));
        });
        const ticks = Math.min(5, windowRows.length);
        one('.axis').replaceChildren(...Array.from({length: ticks}, (_, i) =>
            element('span', rows[dayAt(i, Math.max(1, ticks - 1))][0])));
        reset.disabled = first === base && end === last;
    }

    function show(day) {
        const size = plot.getBoundingClientRect().width;
        if (last < 0 || !size) return;
        focusDay = Math.max(first, Math.min(end, day));
        const [date, ...values] = rows[focusDay];
        tooltip.replaceChildren(element('div', date, 'date'));
        values.forEach((value, i) => {
            if (!visible[i]) return;
            const line = element('div', '', 'row'), key = element('i');
            const border = paths[i].hasAttribute('stroke-dasharray') ? 'dashed' : 'solid';
            key.style.borderTop = `2px ${border} ${paths[i].style.stroke}`;
            const number = value === null ? '—' : `${value.toFixed(2)}%`;
            line.append(key, element('b', number), element('span', names[i]));
            tooltip.append(line);
        });
        if (visible[0] && visible[1] && values[0] !== null && values[1] !== null) {
            const delta = values[1] - values[0];
            const diff = `${names[1]} − ${names[0]}：${delta >= 0 ? '+' : ''}${delta.toFixed(2)} 点`;
            tooltip.append(element('div', diff, 'diff'));
        }
        const px = fraction(focusDay) * size;
        crosshair.style.left = `${px}px`;
        crosshair.hidden = tooltip.hidden = false;
        tooltip.style.left = '0px';
        const space = tooltip.offsetWidth + 12;
        tooltip.style.left = `${px + space <= size ? px + 12 : Math.max(0, px - space)}px`;
    }

    function pointer(e) {
        const box = plot.getBoundingClientRect();
        return {box, x: Math.max(0, Math.min(box.width, e.clientX - box.left))};
    }
    function clearDrag() {
        drag = null;
        selection.hidden = true;
    }
    plot.onpointerdown = e => {
        const {box, x} = pointer(e);
        if (e.button !== 0 || drag || first >= end || !box.width) return;
        drag = {id: e.pointerId, start: x};
        plot.setPointerCapture(e.pointerId);
        hide();
    };
    plot.onpointermove = e => {
        const {box, x} = pointer(e);
        if (!drag && box.width) show(dayAt(x, box.width));
        if (e.pointerId === drag?.id) {
            selection.style.left = `${Math.min(x, drag.start)}px`;
            selection.style.width = `${Math.abs(x - drag.start)}px`;
            selection.hidden = false;
        }
    };
    plot.onpointerup = e => {
        if (e.pointerId !== drag?.id) return;
        const {box, x} = pointer(e);
        if (box.width && Math.abs(x - drag.start) >= 6) {
            draw(dayAt(Math.min(x, drag.start), box.width), dayAt(Math.max(x, drag.start), box.width));
        }
        clearDrag();
        if (e.pointerType === 'mouse' && e.clientX >= box.left && e.clientX <= box.right &&
            e.clientY >= box.top && e.clientY <= box.bottom) show(dayAt(x, box.width));
    };
    plot.onlostpointercapture = e => { if (e.pointerId === drag?.id) clearDrag(); };
    plot.onpointerleave = plot.onblur = hide;
    plot.onfocus = () => show(focusDay ?? end);
    plot.onkeydown = e => {
        if (last < 0 || e.key === 'Escape') return hide();
        const step = e.shiftKey ? 20 : 1, day = focusDay ?? end;
        const keys = {ArrowLeft: day - step, ArrowRight: day + step, Home: first, End: end};
        if (!Number.isInteger(keys[e.key])) return;
        e.preventDefault();
        show(keys[e.key]);
    };
    panel.querySelectorAll('[data-series]').forEach((button, i) => {
        button.onclick = () => {
            if (visible[i] && visible.filter(Boolean).length === 1) return;
            visible[i] = !visible[i];
            button.setAttribute('aria-pressed', String(visible[i]));
            paths[i].style.display = visible[i] ? '' : 'none';
            draw();
        };
    });
    reset.onclick = () => draw(base, last);
    draw();
    return years => {
        base = rangeStart(rows, years);
        draw(base, last);
    };
}

const charts = [...document.querySelectorAll('.chart')].map(mountChart);
const rangeButtons = document.querySelectorAll('[data-range]');
rangeButtons.forEach(button => {
    button.onclick = () => {
        rangeButtons.forEach(item => item.setAttribute('aria-pressed', String(item === button)));
        charts.forEach(apply => apply(button.dataset.range));
    };
});
