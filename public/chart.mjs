import { DAY, segments } from './data-view.mjs';

const GRID = '#303033';
const AXIS = '#a1a1a6';
const ACCENT = '#edb667';

export const BENCHMARK_STYLE = { color: ACCENT, dash: [], fill: true };
export const RECONSTRUCTION_STYLE = { color: '#aaa4a0', dash: [5, 4] };

const PROVIDER_COLORS = ['#9ac0c9', '#bca9ce', '#a8ba91', '#cb9d8d', '#a6b3c8', '#bfaf87'];
const PROVIDER_DASHES = [[5, 4], [2, 3], [8, 3, 2, 3], []];

export function providerStyle(index) {
  return {
    color: PROVIDER_COLORS[index % PROVIDER_COLORS.length],
    dash: PROVIDER_DASHES[Math.floor(index / PROVIDER_COLORS.length) % PROVIDER_DASHES.length],
  };
}

function scale(values) {
  const min = Math.min(...values);
  const max = Math.max(...values);
  const span = Math.max(max - min, Math.abs(max) * .12, .000001);
  const increment = span / 3;
  const order = 10 ** Math.floor(Math.log10(increment));
  const step = ([1, 2, 2.5, 5, 10].find(value => value * order >= increment) || 10) * order;
  const low = Math.max(0, Math.floor((min - span * .12) / step) * step);
  const high = Math.ceil((max + span * .12) / step) * step;
  const rows = Math.round((high - low) / step);
  const ticks = Array.from({ length: rows + 1 }, (_, index) => Number((low + step * index).toPrecision(9)));
  return { low, high, ticks };
}

export class LineChart {
  constructor(container) {
    this.container = container;
    this.canvas = document.createElement('canvas');
    this.canvas.tabIndex = 0;
    this.canvas.setAttribute('role', 'img');
    this.empty = document.createElement('p');
    this.empty.className = 'plot-empty';
    this.tooltip = document.createElement('div');
    this.tooltip.className = 'plot-tooltip';
    this.tooltip.setAttribute('aria-hidden', 'true');
    this.tooltip.hidden = true;
    this.announcement = document.createElement('p');
    this.announcement.className = 'sr-only';
    this.announcement.setAttribute('role', 'status');
    container.replaceChildren(this.canvas, this.empty, this.tooltip, this.announcement);
    this.context = this.canvas.getContext('2d');
    new ResizeObserver(() => this.draw()).observe(container);
    document.fonts?.ready.then(() => this.draw());
    this.canvas.addEventListener('pointermove', (event) => this.pointAt(event));
    this.canvas.addEventListener('pointerdown', (event) => this.pointAt(event));
    this.canvas.addEventListener('pointerleave', () => {
      if (document.activeElement !== this.canvas) this.highlight(null);
    });
    this.canvas.addEventListener('blur', () => this.highlight(null));
    this.canvas.addEventListener('keydown', (event) => this.navigate(event));
  }

  set(series, options) {
    this.series = series.map(line => ({
      ...line,
      groups: segments(line.points, line.cadenceDays),
      observations: new Map(line.points.map(point => [point.time, point])),
    }));
    this.options = options;
    this.times = [...new Set(series.flatMap(line => line.points.map(point => point.time)))].sort((a, b) => a - b);
    this.values = series.flatMap(line => line.points.map(point => point.value));
    const empty = !this.times.length || !this.context;
    this.canvas.hidden = empty;
    this.canvas.setAttribute('aria-label', options.aria);
    this.empty.hidden = !empty;
    this.empty.textContent = options.empty;
    this.highlight(null);
  }

  draw() {
    if (this.canvas.hidden || !this.times?.length) return;
    const { width, height } = this.container.getBoundingClientRect();
    if (!width || !height) return;
    const { context: ctx } = this;
    const ratio = window.devicePixelRatio || 1;
    if (this.canvas.width !== Math.round(width * ratio) || this.canvas.height !== Math.round(height * ratio)) {
      this.canvas.width = Math.round(width * ratio);
      this.canvas.height = Math.round(height * ratio);
    }
    ctx.setTransform(ratio, 0, 0, ratio, 0, 0);
    ctx.clearRect(0, 0, width, height);
    ctx.font = '11px "Geist Mono", ui-monospace, monospace';
    const { low, high, ticks } = scale(this.values);
    const labels = ticks.map(this.options.tickValue);
    const left = Math.max(...labels.map(label => ctx.measureText(label).width), 30) + 12;
    const right = width - 10;
    const top = 10;
    const bottom = height - 24;
    const first = this.times[0];
    const last = this.times.at(-1);
    const x = time => first === last ? (left + right) / 2 : left + (time - first) / (last - first) * (right - left);
    const y = value => bottom - (value - low) / (high - low) * (bottom - top);
    this.bounds = { left, right, top, bottom, x, y };

    ctx.lineWidth = 1;
    ctx.strokeStyle = GRID;
    ctx.fillStyle = AXIS;
    ctx.textAlign = 'right';
    ctx.textBaseline = 'middle';
    ticks.forEach((tick, index) => {
      const position = Math.round(y(tick)) + .5;
      ctx.beginPath();
      ctx.moveTo(left, position);
      ctx.lineTo(right, position);
      ctx.stroke();
      ctx.fillText(labels[index], left - 8, position);
    });

    for (const line of this.series) {
      ctx.strokeStyle = line.color;
      ctx.fillStyle = line.color;
      ctx.lineWidth = line.fill ? 2 : 1.7;
      ctx.lineCap = 'round';
      ctx.lineJoin = 'round';
      for (const group of line.groups) {
        ctx.beginPath();
        ctx.moveTo(x(group[0].time), y(group[0].value));
        for (const point of group.slice(1)) ctx.lineTo(x(point.time), y(point.value));
        if (line.fill && group.length > 1) {
          ctx.save();
          ctx.lineTo(x(group.at(-1).time), bottom);
          ctx.lineTo(x(group[0].time), bottom);
          ctx.closePath();
          ctx.globalAlpha = .08;
          ctx.fill();
          ctx.restore();
          ctx.beginPath();
          ctx.moveTo(x(group[0].time), y(group[0].value));
          for (const point of group.slice(1)) ctx.lineTo(x(point.time), y(point.value));
        }
        ctx.setLineDash(line.dash || []);
        if (group.length > 1) ctx.stroke();
        ctx.setLineDash([]);
        if (group.length === 1) this.dot(x(group[0].time), y(group[0].value), 3);
      }
    }

    ctx.fillStyle = AXIS;
    ctx.textBaseline = 'alphabetic';
    const intervals = Math.min(Math.floor((right - left) / 76), Math.floor((last - first) / DAY));
    for (let index = 0; index <= intervals; index++) {
      const time = intervals ? first + (last - first) * index / intervals : first;
      ctx.textAlign = !intervals ? 'center' : index === 0 ? 'left' : index === intervals ? 'right' : 'center';
      ctx.fillText(this.options.axisDate(time, last - first), x(time), height - 5);
    }

    if (this.active === null || this.active === undefined) return;
    const cursor = x(this.active);
    ctx.strokeStyle = AXIS;
    ctx.lineWidth = 1;
    ctx.setLineDash([2, 4]);
    ctx.beginPath();
    ctx.moveTo(cursor, top);
    ctx.lineTo(cursor, bottom);
    ctx.stroke();
    ctx.setLineDash([]);
    for (const line of this.series) {
      const point = line.observations.get(this.active);
      if (!point) continue;
      ctx.fillStyle = line.color;
      this.dot(cursor, y(point.value), 4);
    }
    if (!this.tooltip.hidden) {
      const tipWidth = this.tooltip.offsetWidth;
      this.tooltip.style.left = `${Math.max(4, Math.min(width - tipWidth - 4, cursor + 12))}px`;
    }
  }

  dot(x, y, radius) {
    const { context } = this;
    context.beginPath();
    context.arc(x, y, radius, 0, Math.PI * 2);
    context.fill();
  }

  pointAt(event) {
    if (!this.bounds || !this.times.length) return;
    const position = event.clientX - this.canvas.getBoundingClientRect().left;
    const { x } = this.bounds;
    const nearest = this.times.reduce((best, time) => Math.abs(x(time) - position) < Math.abs(x(best) - position) ? time : best);
    this.highlight(nearest);
  }

  navigate(event) {
    const { key } = event;
    if (key === 'Escape') {
      this.highlight(null);
      return;
    }
    if (!['ArrowLeft', 'ArrowRight', 'Home', 'End'].includes(key)) return;
    event.preventDefault();
    const current = this.times.indexOf(this.active);
    let next = Math.max(0, current + (key === 'ArrowLeft' ? -1 : 1));
    if (key === 'Home') next = 0;
    if (key === 'End') next = this.times.length - 1;
    this.highlight(this.times[Math.min(next, this.times.length - 1)], true);
  }

  highlight(time, announce = false) {
    this.active = time;
    this.tooltip.hidden = time === null;
    if (time !== null) {
      const heading = document.createElement('strong');
      heading.textContent = this.options.date(time);
      const rows = this.series.flatMap((line) => {
        const point = line.observations.get(time);
        if (!point) return [];
        const row = document.createElement('div');
        const swatch = document.createElement('span');
        swatch.className = 'plot-key';
        swatch.style.setProperty('--series-color', line.color);
        const label = document.createElement('span');
        label.textContent = line.label;
        const value = document.createElement('b');
        value.textContent = this.options.formatValue(point.value);
        row.append(swatch, label, value);
        return [row];
      });
      this.tooltip.replaceChildren(heading, ...rows);
      if (announce) this.announcement.textContent = [heading, ...rows].map(row => row.textContent).join(', ');
    }
    this.draw();
  }
}
