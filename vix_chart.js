'use strict';

function mountChart(panel) {
    const {top: ceiling, rows} = JSON.parse(panel.querySelector('.chart-data').textContent);
    const plot = panel.querySelector('.plot');
    const svg = plot.querySelector('svg');
    const {width, height} = svg.viewBox.baseVal;
    const paths = svg.querySelectorAll('.series path');
    const buttons = panel.querySelectorAll('[data-series]');
    const reset = panel.querySelector('.reset');
    const axis = panel.querySelector('.axis');
    const selection = plot.querySelector('.selection');
    const crosshair = plot.querySelector('.crosshair');
    const tooltip = plot.querySelector('.tooltip');
    const labels = [...panel.querySelectorAll('.series-label')].map(label => label.textContent);
    const last = rows.length - 1;
    let firstDay = 0;
    let lastDay = last;
    let active = 'all';
    let drag = null;

    function fraction(day) {
        return firstDay === lastDay ? 0.5 : (day - firstDay) / (lastDay - firstDay);
    }

    function dayAt(x, plotWidth) {
        return firstDay + Math.round(x / plotWidth * (lastDay - firstDay));
    }

    function renderRange() {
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
        const tickCount = Math.min(4, lastDay - firstDay + 1);
        for (let i = 0; i < tickCount; i++) {
            const tick = document.createElement('span');
            const day = firstDay + Math.round(i * (lastDay - firstDay) / Math.max(1, tickCount - 1));
            tick.textContent = rows[day][0];
            axis.append(tick);
        }
        reset.disabled = firstDay === 0 && lastDay === last;
    }

    function hideHover() {
        crosshair.hidden = tooltip.hidden = true;
    }

    function showHover(x, plotWidth) {
        if (last < 0 || !plotWidth) return;
        const day = dayAt(x, plotWidth);
        const [date, ...values] = rows[day];
        const heading = document.createElement('strong');
        heading.textContent = date;
        tooltip.replaceChildren(heading);
        values.forEach((value, series) => {
            if (active !== 'all' && active !== String(series)) return;
            const line = document.createElement('div');
            line.textContent = `${labels[series]}：${value === null ? '无数据' : `${value}%`}`;
            tooltip.append(line);
        });
        const px = fraction(day) * plotWidth;
        crosshair.style.left = `${px}px`;
        crosshair.hidden = tooltip.hidden = false;
        tooltip.style.left = '0px';
        const tipWidth = tooltip.offsetWidth;
        const left = px + tipWidth + 10 <= plotWidth ? px + 10 : px - tipWidth - 10;
        tooltip.style.left = `${Math.max(0, left)}px`;
    }

    function pointerX(event, rect) {
        return Math.max(0, Math.min(rect.width, event.clientX - rect.left));
    }

    function clearDrag() {
        drag = null;
        selection.hidden = true;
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
            showHover(x, rect.width);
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
            const left = dayAt(Math.min(x, drag.start), rect.width);
            const right = dayAt(Math.max(x, drag.start), rect.width);
            firstDay = left;
            lastDay = right;
            renderRange();
        }
        clearDrag();
        if (event.pointerType === 'mouse' && event.clientX >= rect.left &&
            event.clientX <= rect.right && event.clientY >= rect.top && event.clientY <= rect.bottom) {
            showHover(x, rect.width);
        }
    });

    plot.addEventListener('lostpointercapture', event => {
        if (event.pointerId === drag?.id) clearDrag();
    });
    plot.addEventListener('pointerleave', hideHover);

    buttons.forEach(button => button.addEventListener('click', () => {
        active = button.dataset.series;
        buttons.forEach(item => item.setAttribute('aria-pressed', String(item === button)));
        paths.forEach((path, series) => {
            path.style.display = active === 'all' || active === String(series) ? '' : 'none';
        });
        hideHover();
    }));

    reset.addEventListener('click', () => {
        firstDay = 0;
        lastDay = last;
        hideHover();
        renderRange();
    });

    renderRange();
}

document.querySelectorAll('.chart').forEach(mountChart);
