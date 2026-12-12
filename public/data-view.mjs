export const DAY = 86_400_000;

const CADENCE_DAYS = { daily: 1, weekly: 7, monthly: 31, irregular: 0 };

export const MARKET_ORDER = ['on_demand', 'spot', 'community', 'shared', 'reserved', 'reserved_1y', 'reserved_3y', 'serverless'];

const POPULAR_BENCHMARKS = [
  'h100-sxm', 'h200', 'b200', 'b300', 'a100-80', 'l40s', 'rtx-4090', 'rtx-5090', 'mi300x',
];
export function publicURL(value) {
  if (typeof value !== 'string') return '';
  try {
    const url = new URL(value);
    return url.protocol === 'https:' && !url.username && !url.password ? url.href : '';
  } catch {
    return '';
  }
}

export function selectPoints(points, days, snapshot) {
  const anchor = Date.parse(snapshot);
  const end = Number.isFinite(anchor) ? Math.floor(anchor / DAY) * DAY : Infinity;
  const start = days && Number.isFinite(end) ? end - (days - 1) * DAY : -Infinity;
  const observations = new Map();

  for (const point of points || []) {
    if (!point || !/^\d{4}-\d{2}-\d{2}$/.test(point.date) || !Number.isFinite(point.value)) continue;
    const time = Date.parse(point.date);
    if (!Number.isFinite(time) || new Date(time).toISOString().slice(0, 10) !== point.date) continue;
    if (time >= start && time <= end) observations.set(time, { ...point, time });
  }
  return [...observations.values()].sort((first, second) => first.time - second.time);
}

export function benchmarkModels(series, panels = {}) {
  // 日度基准由采集任务按固定样本生成，页面直接使用发布结果。
  const models = new Map(Object.entries(panels).map(([gpu, panel]) => [gpu, selectPoints(panel.points, 0)]));
  for (const line of series) {
    if (line.provider || line.market !== 'on_demand') continue;
    const daily = models.get(line.gpu) || [];
    // 从真实日度数据开始的日期切换口径，周度数据只用于此前的历史。
    const weekly = selectPoints(line.points.filter(point =>
      point.cadence === 'weekly' && point.sample >= 2 && point.value > 0 &&
      point.segment === 'observed' && point.source === 'gpu-economy-history' &&
      (!daily.length || point.date < daily[0].date)), 0);
    if (daily.length || weekly.length >= 2) {
      models.set(line.gpu, [...weekly, ...daily]);
    }
  }
  const priority = id => {
    const index = POPULAR_BENCHMARKS.indexOf(id);
    return index < 0 ? POPULAR_BENCHMARKS.length : index;
  };
  return new Map([...models].sort(([a], [b]) => priority(a) - priority(b) || a.localeCompare(b)));
}

export function segments(points, cadenceDays = 1) {
  const groups = [];
  let previous = null;
  for (const point of points) {
    const interval = CADENCE_DAYS[point.cadence] ?? cadenceDays;
    if (!previous || point.time - previous.time > interval * DAY ||
        point.source !== previous.source || point.segment !== previous.segment ||
        point.cadence !== previous.cadence) groups.push([]);
    groups.at(-1).push(point);
    previous = point;
  }
  return groups;
}

export function marketSort(first, second) {
  const rank = (market) => {
    const index = MARKET_ORDER.indexOf(market);
    return index === -1 ? MARKET_ORDER.length : index;
  };
  return rank(first) - rank(second) || first.localeCompare(second);
}

export function filterQuotes(quotes, filters, { gpus, providers }) {
  const terms = filters.query?.toLocaleLowerCase().trim().split(/\s+/).filter(Boolean) || [];
  return quotes.filter((quote) => {
    if (filters.gpu && filters.gpu !== quote.gpu) return false;
    if (filters.provider && filters.provider !== quote.provider) return false;
    if (filters.market && filters.market !== quote.market) return false;
    if (!terms.length) return true;
    const text = [
      gpus.get(quote.gpu)?.name, quote.gpu, providers.get(quote.provider)?.name, quote.provider,
      quote.region, quote.configuration,
    ].filter(Boolean).join(' ').toLocaleLowerCase();
    return terms.every((term) => text.includes(term));
  });
}
