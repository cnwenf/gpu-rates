import { copy } from './copy.mjs';
import { DAY, benchmarkModels, filterQuotes, marketSort, publicURL, selectPoints } from './data-view.mjs?v=2';
import { BENCHMARK_STYLE, LineChart, RECONSTRUCTION_STYLE, providerStyle } from './chart.mjs';

const PAGE_SIZE = 18;
const RANGES = [30, 90, 365, 0];
const $ = id => document.getElementById(id);
const filters = { query: '', gpu: '', provider: '', market: '' };
const sort = { field: null, direction: 1 };
const chartRanges = { index: 365, history: 365 };
const historyChoice = { gpu: '', market: '', providers: new Set() };

let language = 'en';
let messages = copy.en;
let formatters;
let snapshot;
let catalog;
let benchmarks = new Map();
let benchmarkGPU = 'h100-sxm';
let selectedView = 'quotes';
let quotePage = 1;
let loadFailed = false;
let currentRows = [];
let activeQuote = null;
const chartData = { index: null, history: null };

function element(tag, value, className) {
  const node = document.createElement(tag);
  if (value !== undefined && value !== null) node.textContent = value;
  if (className) node.className = className;
  return node;
}

function icon(name) {
  const svg = document.createElementNS('http://www.w3.org/2000/svg', 'svg');
  const use = document.createElementNS('http://www.w3.org/2000/svg', 'use');
  svg.classList.add('icon');
  svg.setAttribute('aria-hidden', 'true');
  use.setAttribute('href', `icons.svg#${name}`);
  svg.append(use);
  return svg;
}

function format(template, values) {
  return template.replace(/\{(\w+)\}/g, (_, name) => values[name] ?? '');
}

function t(name, values) {
  const template = messages[name];
  return values ? format(template, values) : template;
}

function readable(value) {
  if (!value) return '—';
  const words = String(value).replace(/[_-]/g, ' ');
  return words[0].toUpperCase() + words.slice(1);
}

function marketName(id) {
  return messages.markets[id] || readable(id);
}

function availabilityName(availability) {
  return t({
    'in-stock': 'inStock', 'out-of-stock': 'outOfStock', 'not-reported': 'notReported',
  }[availability]) || readable(availability);
}

function statusName(status) {
  return t(status) || readable(status);
}

function currencyOptions(maximumFractionDigits = 3) {
  return { style: 'currency', currency: 'USD', minimumFractionDigits: 2, maximumFractionDigits };
}

function updateFormatters() {
  formatters = {
    integer: new Intl.NumberFormat(language),
    percent: new Intl.NumberFormat(language, { style: 'percent', signDisplay: 'exceptZero', maximumFractionDigits: 1 }),
    price: new Intl.NumberFormat(language, currencyOptions()),
    smallPrice: new Intl.NumberFormat(language, currencyOptions(6)),
    tick: new Intl.NumberFormat(language, { maximumFractionDigits: 6 }),
    date: new Intl.DateTimeFormat(language, { dateStyle: 'medium', timeZone: 'UTC' }),
    timestamp: new Intl.DateTimeFormat(language, { dateStyle: 'medium', timeStyle: 'short', timeZone: 'UTC' }),
    day: new Intl.DateTimeFormat(language, { month: 'short', day: 'numeric', timeZone: 'UTC' }),
    month: new Intl.DateTimeFormat(language, { month: 'short', year: '2-digit', timeZone: 'UTC' }),
  };
}

function dateLabel(value, timestamp = false) {
  const time = typeof value === 'number' ? value : Date.parse(value);
  if (!Number.isFinite(time)) return '—';
  return timestamp
    ? `${formatters.timestamp.format(time)} UTC`
    : formatters.date.format(time);
}

const amount = (value) => (value < .01 ? formatters.smallPrice : formatters.price).format(value);
const number = value => formatters.integer.format(value);
const gpuName = id => catalog?.gpus.get(id)?.name || id;
const providerName = id => catalog?.providers.get(id)?.name || id;
const sourceName = id => catalog?.sources.get(id)?.name || readable(id);

function sourceLink(value, label) {
  const href = publicURL(value);
  if (!href) return null;
  const link = element('a', label);
  link.href = href;
  link.target = '_blank';
  link.rel = 'noopener noreferrer';
  return link;
}

function selectOptions(select, options, value) {
  select.replaceChildren(...options.map(([id, label]) => {
    const option = element('option', label);
    option.value = id;
    return option;
  }));
  select.value = value;
  if (select.selectedIndex < 0 && options.length) select.selectedIndex = 0;
  select.disabled = !options.length;
}

function storedLanguage() {
  try {
    return localStorage.getItem('gpu-rates-language') || 'auto';
  } catch {
    return 'auto';
  }
}

function browserLanguage() {
  return navigator.languages?.[0] || navigator.language || 'en';
}

function setLanguage(value) {
  $('language').value = ['en', 'zh-Hans'].includes(value) ? value : 'auto';
  language = value === 'zh-Hans' || ($('language').value === 'auto' && /^zh(?:-|$)/i.test(browserLanguage())) ? 'zh-Hans' : 'en';
  messages = copy[language];
  updateFormatters();
  document.documentElement.lang = language;
  document.title = t('title');
  document.querySelector('meta[name="description"]').content = t('description');
  for (const node of document.querySelectorAll('[data-copy]')) node.textContent = t(node.dataset.copy);
  for (const node of document.querySelectorAll('[data-aria]')) node.setAttribute('aria-label', t(node.dataset.aria));
  for (const node of document.querySelectorAll('[data-placeholder]')) node.placeholder = t(node.dataset.placeholder);
  for (const group of ['index', 'history']) renderRanges(group);
  if (snapshot) renderSnapshot();
  else renderPending();
}

function renderRanges(group) {
  const control = $(`${group}-ranges`);
  if (!control.children.length) {
    for (const days of RANGES) {
      const button = element('button');
      button.type = 'button';
      button.dataset.days = days;
      button.addEventListener('click', () => {
        chartRanges[group] = days;
        renderRanges(group);
        if (group === 'index') renderIndex();
        else renderHistoryLines();
      });
      control.append(button);
    }
  }
  for (const button of control.children) {
    const days = Number(button.dataset.days);
    button.textContent = messages.ranges[days];
    button.setAttribute('aria-pressed', String(chartRanges[group] === days));
  }
}

function catalogFrom(data) {
  return {
    providers: new Map(data.providers.map(provider => [provider.id, provider])),
    gpus: new Map(data.gpus.map(gpu => [gpu.id, gpu])),
    sources: new Map(data.sources.map(source => [source.id || source.name, source])),
  };
}

function entityOptions(values, name) {
  return [...new Set(values)].map(id => [id, name(id)]).sort((a, b) => a[1].localeCompare(b[1], language, { numeric: true }));
}

function coverageItem(label, count) {
  const group = element('div');
  group.append(element('dt', t(label)), element('dd', number(count)));
  return group;
}

function renderSnapshot() {
  const current = snapshot.quotes.filter(isCurrentQuote);
  $('coverage').replaceChildren(
    coverageItem('gpusCount', new Set(current.map(quote => quote.gpu)).size),
    coverageItem('providersCount', new Set(current.map(quote => quote.provider)).size),
    coverageItem('quotesCount', current.length),
  );
  $('updated').textContent = snapshot.updated
    ? t('updated', { date: dateLabel(snapshot.updated, snapshot.updated.includes('T')) })
    : '';
  renderQuoteFilters();
  const modelIDs = new Set([...snapshot.series.map(line => line.gpu), ...snapshot.quotes.map(row => row.gpu)]);
  if (!modelIDs.has(historyChoice.gpu)) {
    historyChoice.gpu = [...modelIDs].find(id => /h100.sxm/i.test(id))
      || snapshot.series[0]?.gpu || snapshot.quotes[0]?.gpu || '';
  }
  selectOptions($('history-gpu'), entityOptions(modelIDs, gpuName), historyChoice.gpu);
  selectOptions($('index-gpu'), [...benchmarks.keys()].map(id => [id, gpuName(id)]), benchmarkGPU);
  benchmarkGPU = $('index-gpu').value;
  renderQuotes();
  renderIndex();
  renderHistory();
  renderSources();
  if (activeQuote) renderQuoteDetail(activeQuote);
}

function renderPending() {
  const message = t(loadFailed ? 'loadError' : 'loading');
  $('results').textContent = message;
  $('quote-rows').replaceChildren(emptyRow(message));
  for (const group of ['index', 'history']) {
    charts[group].set([], chartOptions(t('indexHeading'), amount, message));
  }
}

function emptyRow(message) {
  const row = element('tr');
  const cell = element('td', message, 'blank');
  cell.colSpan = 5;
  row.append(cell);
  return row;
}

function isCurrentQuote(quote) {
  return (!quote.status || quote.status === 'live') && quote.availability !== 'out-of-stock';
}

function visibleQuotes() {
  return $('include-previous').checked ? snapshot.quotes : snapshot.quotes.filter(isCurrentQuote);
}

function renderQuoteFilters() {
  if (!snapshot) return;
  const rows = visibleQuotes();
  selectOptions($('filter-gpu'), [['', t('allGpus')], ...entityOptions(rows.map(row => row.gpu), gpuName)], filters.gpu);
  selectOptions($('filter-provider'), [['', t('allProviders')], ...entityOptions(rows.map(row => row.provider), providerName)], filters.provider);
  const markets = [...new Set(rows.map(quote => quote.market))].sort(marketSort);
  selectOptions($('filter-market'), [['', t('allMarkets')], ...markets.map(id => [id, marketName(id)])], filters.market);
  for (const field of ['gpu', 'provider', 'market']) filters[field] = $(`filter-${field}`).value;
}

function sortedQuotes(data) {
  const { field, direction } = sort;
  const compare = (a, b) => a.localeCompare(b, language, { numeric: true });
  return data.sort((a, b) => {
    if (field === 'price') return direction * (a.price - b.price);
    if (field === 'provider') return direction * compare(providerName(a.provider), providerName(b.provider));
    if (field === 'gpu') return direction * compare(gpuName(a.gpu), gpuName(b.gpu));
    const availabilityRank = quote => isCurrentQuote(quote) ? 0 : 1;
    return availabilityRank(a) - availabilityRank(b) || compare(gpuName(a.gpu), gpuName(b.gpu)) || a.price - b.price;
  });
}

function quoteStatus(quote) {
  if (quote.availability === 'out-of-stock') return availabilityName(quote.availability);
  return quote.status && quote.status !== 'live' ? statusName(quote.status) : '';
}

function quoteRow(quote, rowIndex) {
  const gpu = gpuName(quote.gpu);
  const provider = providerName(quote.provider);
  const row = element('tr', null, 'quote');
  const gpuCell = element('td');
  const gpuButton = element('button', gpu, 'gpu-button');
  gpuButton.type = 'button';
  gpuButton.dataset.gpu = quote.gpu;
  gpuButton.dataset.market = quote.market;
  gpuButton.setAttribute('aria-label', t('gpuAction', { gpu }));
  gpuCell.append(gpuButton, element('span', provider, 'sub mobile-sub'));
  const providerCell = element('td', provider, 'provider-col');
  const marketCell = element('td', marketName(quote.market), 'market-col');
  if (quote.region) marketCell.append(element('span', quote.region, 'sub'));
  const priceCell = element('td', amount(quote.price), 'number');
  priceCell.append(element('span', marketName(quote.market), 'sub mobile-sub'));
  const status = quoteStatus(quote);
  if (status) priceCell.append(element('span', status, 'sub status-label'));
  const sourceCell = element('td', null, 'source-col');
  const button = element('button', null, 'source-button text-button');
  button.type = 'button';
  button.dataset.quote = rowIndex;
  button.setAttribute('aria-label', t('sourceAction', { gpu, provider }));
  button.append(element('span', t('sourceButton')), icon('info'));
  sourceCell.append(button);
  row.append(gpuCell, providerCell, marketCell, priceCell, sourceCell);
  return row;
}

function renderQuotes() {
  if (!snapshot) return;
  const quotes = visibleQuotes();
  const rows = sortedQuotes(filterQuotes(quotes, filters, catalog));
  const pages = Math.max(1, Math.ceil(rows.length / PAGE_SIZE));
  quotePage = Math.min(quotePage, pages);
  const offset = (quotePage - 1) * PAGE_SIZE;
  currentRows = rows.slice(offset, offset + PAGE_SIZE);
  $('results').textContent = rows.length
    ? t('result', { first: number(offset + 1), last: number(offset + currentRows.length), count: number(rows.length) })
    : t(quotes.length ? 'noRows' : 'noQuotes');
  $('quote-rows').replaceChildren(...(rows.length
    ? currentRows.map(quoteRow)
    : [emptyRow(t(quotes.length ? 'noRows' : 'noQuotes'))]));
  $('pager').hidden = pages <= 1;
  $('prev').disabled = quotePage <= 1;
  $('next').disabled = quotePage >= pages;
  $('page-count').textContent = t('page', { page: number(quotePage), pages: number(pages) });
  $('reset').hidden = !Object.values(filters).some(Boolean);
  for (const button of document.querySelectorAll('[data-sort]')) {
    const th = button.closest('th');
    const active = button.dataset.sort === sort.field;
    if (active) th.setAttribute('aria-sort', sort.direction === 1 ? 'ascending' : 'descending');
    else th.removeAttribute('aria-sort');
    button.querySelector('use').setAttribute('href', `icons.svg#${active ? sort.direction === 1 ? 'up' : 'down' : 'sort'}`);
  }
}

function chartOptions(label, formatter, empty, unit = '') {
  return {
    aria: `${label}${unit ? `, ${unit}` : ''}. ${t('chartKeys')}`,
    empty,
    tickValue: value => formatters.tick.format(value),
    formatValue: formatter,
    date: value => dateLabel(value),
    axisDate: (value, span) => (span > 125 * DAY ? formatters.month : formatters.day).format(value),
  };
}

function linePoints(line, group) {
  return selectPoints(line.points, chartRanges[group], snapshot.updated).map(point => ({
    ...point,
    cadence: point.cadence || line.cadence || 'daily',
  }));
}

function caption(series) {
  const all = series.flatMap(line => line.points);
  if (!all.length) return '';
  const times = [...new Set(all.map(point => point.time))].sort((a, b) => a - b);
  const cadences = [...new Set(all.map(point => point.cadence))].map(value => t(value) || readable(value));
  const periods = `${cadences.join(' / ')} · ${times.length === 1 ? t('oneDate') : t('dates', { count: number(times.length) })}`;
  return times.length === 1
    ? t('singleDate', { date: dateLabel(times[0]), periods })
    : t('coverage', { first: dateLabel(times[0]), last: dateLabel(times.at(-1)), periods });
}

function legendItem(line) {
  const item = element('span', null, 'legend-item');
  const swatch = element('span', null, line.dash?.length ? 'legend-line dashed' : 'legend-line');
  swatch.style.setProperty('--series-color', line.color);
  swatch.setAttribute('aria-hidden', 'true');
  item.append(swatch, element('span', line.label));
  return item;
}

function benchmarkLines(points) {
  return [
    { label: t('reconstructed'), points: points.filter(point => point.segment === 'reconstructed'), ...RECONSTRUCTION_STYLE },
    { label: t('observed'), points: points.filter(point => point.segment === 'observed'), ...BENCHMARK_STYLE },
  ].filter(line => line.points.length);
}

function renderBenchmarkSources(points) {
  $('index-method').hidden = !points.length;
  const rows = [
    ['observed', 'benchmarkObserved', 'https://gpueconomy.com/methodology', 'sourceMethod'],
    ['reconstructed', 'benchmarkReconstructed', 'https://github.com/skypilot-org/skypilot-catalog', 'catalogSource'],
  ].map(([segment, description, url, link]) => {
    const weeks = points.filter(point => point.segment === segment);
    const detail = element('div');
    detail.append(element('p', weeks.length ? t(description) : t('benchmarkNoArchive')));
    if (weeks.length) {
      detail.append(element('p', caption([{ points: weeks }]), 'benchmark-coverage'), sourceLink(url, t(link)));
    }
    return fact(t(segment), detail);
  });
  $('index-provenance').replaceChildren(...rows);
}

function renderIndex() {
  if (!snapshot) return;
  const history = benchmarks.get(benchmarkGPU) || [];
  const points = selectPoints(history, chartRanges.index, snapshot.updated);
  const latest = selectPoints(history, 0, snapshot.updated).findLast(point => point.segment === 'observed');
  const series = benchmarkLines(points);
  const unit = t('priceUnit');
  const label = benchmarkGPU ? `${t('indexHeading')} · ${gpuName(benchmarkGPU)}` : t('indexHeading');

  $('index-value').textContent = latest ? amount(latest.value) : '—';
  $('index-unit').textContent = latest
    ? `${unit} · ${t('benchmarkWeek', { date: dateLabel(latest.time), count: number(latest.sample) })}` : '';
  const earliestComparable = latest && points.find(point => point.source === latest.source && point.segment === latest.segment &&
    point.cadence === latest.cadence && point.time < latest.time && point.value > 0);
  $('index-change').hidden = !earliestComparable;
  if (earliestComparable) $('index-change').textContent = t('vsDate', {
    delta: formatters.percent.format(latest.value / earliestComparable.value - 1),
    date: formatters.day.format(earliestComparable.time),
  });

  $('index-legend').replaceChildren(...series.map(legendItem));
  $('index-caption').textContent = caption(series);
  charts.index.set(series, chartOptions(label, amount, t('noChart'), unit));
  setChartData('index', series, amount);
  renderBenchmarkSources(history);
}

function renderHistory() {
  if (!snapshot) return;
  const lines = snapshot.series.filter(line => line.gpu === historyChoice.gpu);
  const markets = [...new Set([
    ...lines.map(line => line.market),
    ...snapshot.quotes.filter(quote => quote.gpu === historyChoice.gpu).map(quote => quote.market),
  ])].sort(marketSort);
  const withHistory = new Set(lines.map(line => line.market));
  if (!markets.includes(historyChoice.market)) historyChoice.market = markets.find(market => withHistory.has(market)) || markets[0] || '';
  selectOptions($('history-market'), markets.map(id => [id, marketName(id)]), historyChoice.market);

  const providers = entityOptions(lines.filter(line => line.market === historyChoice.market && line.provider).map(line => line.provider), providerName);
  const selectable = new Set(providers.map(([id]) => id));
  historyChoice.providers = new Set([...historyChoice.providers].filter(id => selectable.has(id)));
  const choices = providers.map(([id, name]) => {
    const label = element('label');
    const input = element('input');
    input.type = 'checkbox';
    input.value = id;
    input.checked = historyChoice.providers.has(id);
    label.append(input, document.createTextNode(name));
    return label;
  });
  $('history-providers').replaceChildren(...(choices.length ? choices : [element('p', t('noProviders'))]));
  renderHistoryLines();
}

function renderHistoryLines() {
  if (!snapshot) return;
  const selection = snapshot.series.filter(line => line.gpu === historyChoice.gpu && line.market === historyChoice.market);
  const benchmark = selection.find(line => !line.provider);
  const providerIDs = entityOptions(selection.filter(line => line.provider).map(line => line.provider), providerName).map(([id]) => id);
  const series = selection.filter(line => line.provider && historyChoice.providers.has(line.provider)).map(line => ({
    label: providerName(line.provider), points: linePoints(line, 'history'), ...providerStyle(providerIDs.indexOf(line.provider)),
  }));
  const weekly = historyChoice.market === 'on_demand' && benchmarks.get(historyChoice.gpu);
  if (weekly) {
    series.unshift(...benchmarkLines(selectPoints(weekly, chartRanges.history, snapshot.updated)));
  } else if (benchmark) {
    series.unshift({ label: t('benchmark'), points: linePoints(benchmark, 'history'), ...BENCHMARK_STYLE });
  }
  const model = gpuName(historyChoice.gpu);
  const label = model ? `${model} · ${marketName(historyChoice.market)}` : t('historyHeading');
  $('history-chart-heading').textContent = label;
  $('compare-providers').textContent = historyChoice.providers.size
    ? t('providersChosen', { count: number(historyChoice.providers.size) })
    : t('compareProviders');
  $('history-legend').replaceChildren(...series.filter(line => line.points.length).map(legendItem));
  $('history-caption').textContent = caption(series);
  const empty = !selection.length ? 'noHistory' : !series.length ? 'chooseProvider' : 'noChart';
  charts.history.set(series, chartOptions(label, amount, t(empty), t('priceUnit')));
  setChartData('history', series, amount);
}

function setChartData(group, series, formatter) {
  const details = $(`${group}-data`);
  details.hidden = !series.some(line => line.points.length);
  chartData[group] = { series, formatter };
  if (details.open && !details.hidden) renderChartData(group);
}

function renderChartData(group) {
  const data = chartData[group];
  if (!data) return;
  const table = element('table');
  const thead = element('thead');
  const tbody = element('tbody');
  const heading = element('tr');
  const keys = ['date', 'chartSeries', 'price', 'cadence', group === 'index' ? 'providerSample' : 'samples', 'source'];
  if (group === 'index') keys.push('lowestQuote');
  for (const key of keys) {
    const th = element('th', t(key));
    th.scope = 'col';
    heading.append(th);
  }
  thead.append(heading);
  const all = data.series.flatMap(line => line.points.map(point => ({ point, label: line.label })))
    .sort((a, b) => b.point.time - a.point.time);
  for (const { point, label } of all) {
    const row = element('tr');
    const origin = element('td');
    const url = point.source === 'skypilot-history' ? 'https://gpueconomy.com/methodology#second-hand-history'
      : catalog.sources.get(point.source)?.url;
    const credit = point.source ? sourceName(point.source) : '—';
    origin.append(sourceLink(url, credit) || credit);
    if (point.provisional) origin.append(` · ${t('provisional')}`);
    row.append(
      element('td', dateLabel(point.time)),
      element('td', label),
      element('td', data.formatter(point.value), 'observation-value'),
      element('td', t(point.cadence) || readable(point.cadence)),
      element('td', Number.isFinite(point.sample) ? number(point.sample) : '—'),
      origin,
    );
    if (group === 'index') {
      const cell = element('td');
      const lowest = point.lowestQuote;
      const link = lowest && sourceLink(lowest.url, [providerName(lowest.provider), amount(lowest.value)].filter(Boolean).join(' · '));
      cell.append(link || '—');
      row.append(cell);
    }
    tbody.append(row);
  }
  table.append(thead, tbody);
  $(`${group}-data`).querySelector('.observations').replaceChildren(table);
}

function fact(label, value) {
  const item = element('div');
  const detail = element('dd');
  detail.append(value);
  item.append(element('dt', label), detail);
  return item;
}

function renderSources() {
  const notes = language === 'zh-Hans' ? [] : snapshot.notes || [];
  $('source-notes').replaceChildren(...notes.map(note => element('p', note)));

  const sources = snapshot.sources.map(source => {
    const row = element('div', null, 'source-entry');
    const identity = element('div');
    identity.append(sourceLink(source.url, source.name) || element('span', source.name));
    const license = sourceLink(source.licenseUrl, source.license || 'License');
    if (license || source.license) {
      const credit = element('span', null, 'sub source-credit');
      credit.append(license || source.license);
      identity.append(credit);
    }
    if (source.credit && source.credit !== source.name) identity.append(element('span', source.credit, 'sub source-credit'));
    if (source.description && language === 'en') identity.append(element('span', source.description, 'sub source-credit'));
    const detail = element('div');
    if (source.state && !['ok', 'live'].includes(source.state)) detail.append(element('span', t(source.state) || t('sourceNotUpdated'), 'sub status-label'));
    if (source.checked || source.date) detail.append(element('span', dateLabel(source.checked || source.date), 'sub'));
    row.append(identity, detail);
    return row;
  });
  $('sources-content').replaceChildren(...sources);
}

function renderQuoteDetail(quote) {
  const provider = providerName(quote.provider);
  $('source-heading').textContent = `${gpuName(quote.gpu)} · ${provider}`;
  const info = element('dl', null, 'source-facts');
  const checked = quote.checked || quote.date;
  const dataset = catalog.sources.get(quote.dataset);
  info.append(
    fact(t('priceUnit'), element('strong', amount(quote.price), 'source-quote-value')),
    fact(t('market'), marketName(quote.market)),
    fact(t('region'), quote.region || '—'),
  );
  if (quote.configuration) info.append(fact(t('deployment'), quote.configuration));
  if (Number.isFinite(quote.gpuCount)) info.append(fact(t('gpuCount'), number(quote.gpuCount)));
  if (quote.minCommitment) info.append(fact(t('minCommitment'), String(quote.minCommitment)));
  if (quote.scope) info.append(fact(t('scope'), messages.scopes[quote.scope] || readable(quote.scope)));
  if (Number.isFinite(quote.listedPrice) && quote.listedCurrency) {
    const listed = new Intl.NumberFormat(language, { style: 'currency', currency: quote.listedCurrency, maximumFractionDigits: 6 }).format(quote.listedPrice);
    const unit = messages.listedUnits[quote.listedUnit] || '';
    info.append(fact(t('listedPrice'), [listed, unit].filter(Boolean).join(' · ')));
  }
  if (quote.availability) info.append(fact(t('availability'), availabilityName(quote.availability)));
  if (quote.status) info.append(fact(t('status'), statusName(quote.status)));
  if (checked) info.append(fact(t('checked'), dateLabel(checked, checked.includes('T'))));
  if (dataset) info.append(fact(t('collectedBy'), sourceLink(dataset.url, dataset.name) || dataset.name));
  const link = sourceLink(quote.source, t('originalSource'));
  $('quote-detail').replaceChildren(info, ...(link ? [link] : []));
}

function closeNav() {
  $('nav-toggle').setAttribute('aria-expanded', 'false');
  $('navigation').classList.remove('open');
}

function locationView() {
  const [view, value] = location.hash.slice(1).split('/');
  let gpu;
  try {
    if (value) gpu = decodeURIComponent(value);
  } catch {
    gpu = undefined;
  }
  return { view: view === 'history' ? 'history' : 'quotes', gpu };
}

function setView(view, { gpu, market, updateURL = true, scroll = false, focus = false } = {}) {
  selectedView = view === 'history' ? 'history' : 'quotes';
  if (selectedView === 'history') {
    if (gpu && (!catalog || catalog.gpus.has(gpu))) {
      historyChoice.gpu = gpu;
      $('history-gpu').value = gpu;
    }
    if (market) historyChoice.market = market;
  }
  for (const tab of document.querySelectorAll('[role="tab"]')) {
    const selected = tab.dataset.view === selectedView;
    tab.setAttribute('aria-selected', String(selected));
    tab.tabIndex = selected ? 0 : -1;
    $(tab.dataset.view).hidden = !selected;
    if (selected && focus) tab.focus({ preventScroll: true });
  }
  for (const link of document.querySelectorAll('nav [data-view]')) {
    if (link.dataset.view === selectedView) link.setAttribute('aria-current', 'location');
    else link.removeAttribute('aria-current');
  }
  closeNav();
  if (selectedView === 'history') renderHistory();
  const hash = selectedView === 'history' && historyChoice.gpu
    ? `#history/${encodeURIComponent(historyChoice.gpu)}`
    : `#${selectedView}`;
  if (updateURL && hash !== location.hash) history.pushState(null, '', hash);
  if (scroll) $('compare').scrollIntoView();
}

function syncLocation(scroll = true) {
  const { view, gpu } = locationView();
  setView(view, { gpu, updateURL: false, scroll: scroll && /^#(?:quotes|history)(?:$|\/)/.test(location.hash) });
}

function openSources() {
  closeNav();
  $('sources-dialog').showModal();
}

function bindControls() {
  $('language').addEventListener('change', (event) => {
    try {
      localStorage.setItem('gpu-rates-language', event.target.value);
    } catch {
      // The current selection still applies in storage-restricted browsers.
    }
    setLanguage(event.target.value);
  });

  const nav = $('navigation');
  $('nav-toggle').addEventListener('click', (event) => {
    const expanded = nav.classList.toggle('open');
    event.currentTarget.setAttribute('aria-expanded', String(expanded));
  });
  window.addEventListener('hashchange', () => syncLocation());
  for (const button of document.querySelectorAll('[data-view]')) {
    button.addEventListener('click', (event) => {
      if (event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) return;
      event.preventDefault();
      setView(button.dataset.view, { scroll: button.tagName === 'A', focus: button.tagName === 'A' });
    });
  }
  document.querySelector('[role="tablist"]').addEventListener('keydown', (event) => {
    if (!['ArrowLeft', 'ArrowRight', 'Home', 'End'].includes(event.key)) return;
    event.preventDefault();
    const next = event.key === 'Home' ? 'quotes' : event.key === 'End' ? 'history'
      : selectedView === 'quotes' ? 'history' : 'quotes';
    setView(next, { focus: true });
  });

  $('search').addEventListener('input', (event) => changeFilter('query', event.target.value));
  for (const field of ['gpu', 'provider', 'market']) {
    $(`filter-${field}`).addEventListener('change', (event) => changeFilter(field, event.target.value));
  }
  $('include-previous').addEventListener('change', () => {
    quotePage = 1;
    renderQuoteFilters();
    renderQuotes();
  });
  $('reset').addEventListener('click', () => {
    for (const field of ['query', 'gpu', 'provider', 'market']) filters[field] = '';
    $('search').value = '';
    renderQuoteFilters();
    quotePage = 1;
    renderQuotes();
    $('search').focus();
  });
  for (const button of document.querySelectorAll('[data-sort]')) {
    button.addEventListener('click', () => {
      const field = button.dataset.sort;
      sort.direction = sort.field === field ? -sort.direction : 1;
      sort.field = field;
      quotePage = 1;
      renderQuotes();
    });
  }
  const paginate = (step) => {
    quotePage += step;
    renderQuotes();
    if ($(step > 0 ? 'next' : 'prev').disabled) $(step > 0 ? 'prev' : 'next').focus();
  };
  $('prev').addEventListener('click', () => paginate(-1));
  $('next').addEventListener('click', () => paginate(1));
  $('quote-rows').addEventListener('click', (event) => {
    const button = event.target.closest('button');
    if (!button) return;
    if (button.dataset.gpu) {
      setView('history', { gpu: button.dataset.gpu, market: button.dataset.market, scroll: true, focus: true });
    } else if ('quote' in button.dataset) {
      activeQuote = currentRows[Number(button.dataset.quote)];
      if (!activeQuote) return;
      renderQuoteDetail(activeQuote);
      $('quote-dialog').showModal();
    }
  });

  $('index-gpu').addEventListener('change', (event) => {
    benchmarkGPU = event.target.value;
    renderIndex();
  });
  $('history-gpu').addEventListener('change', (event) => setView('history', { gpu: event.target.value }));
  $('history-market').addEventListener('change', (event) => {
    historyChoice.market = event.target.value;
    renderHistory();
  });
  $('history-providers').addEventListener('change', (event) => {
    const input = event.target;
    if (!input.matches('input[type="checkbox"]')) return;
    if (input.checked) historyChoice.providers.add(input.value);
    else historyChoice.providers.delete(input.value);
    renderHistoryLines();
  });
  const picker = $('provider-details');
  document.addEventListener('click', (event) => {
    if (picker.open && !picker.contains(event.target)) picker.open = false;
    if (nav.classList.contains('open') && !nav.contains(event.target) && !$('nav-toggle').contains(event.target)) closeNav();
  });
  document.addEventListener('keydown', (event) => {
    if (event.key !== 'Escape') return;
    if (picker.open && picker.contains(document.activeElement)) {
      picker.open = false;
      picker.querySelector('summary').focus();
    }
    if (nav.classList.contains('open')) {
      closeNav();
      $('nav-toggle').focus();
    }
  });

  for (const button of document.querySelectorAll('[data-open="sources"]')) button.addEventListener('click', openSources);
  for (const dialog of document.querySelectorAll('dialog')) {
    dialog.querySelector('[data-close]').addEventListener('click', () => dialog.close());
    dialog.addEventListener('click', (event) => {
      if (event.target !== dialog) return;
      const bounds = dialog.getBoundingClientRect();
      if (event.clientX < bounds.left || event.clientX > bounds.right || event.clientY < bounds.top || event.clientY > bounds.bottom) dialog.close();
    });
  }
  $('quote-dialog').addEventListener('close', () => { activeQuote = null; });
  for (const group of ['index', 'history']) {
    $(`${group}-data`).addEventListener('toggle', (event) => {
      if (event.currentTarget.open) renderChartData(group);
    });
  }
  $('retry').addEventListener('click', load);
}

function changeFilter(field, value) {
  filters[field] = value;
  quotePage = 1;
  renderQuotes();
}

async function load() {
  $('retry').disabled = true;
  try {
    const response = await fetch('./data.json', { cache: 'no-cache' });
    if (!response.ok) throw new Error(`HTTP ${response.status}`);
    const data = await response.json();
    if (!['providers', 'gpus', 'quotes', 'series', 'sources'].every(key => Array.isArray(data[key]))) {
      throw new TypeError('Invalid GPU price snapshot');
    }
    data.quotes = data.quotes.filter(quote => quote && quote.gpu && quote.provider && quote.market && Number.isFinite(quote.price) && quote.price >= 0);
    catalog = catalogFrom(data);
    benchmarks = benchmarkModels(data.series);
    snapshot = data;
    renderSnapshot();
    loadFailed = false;
    $('load-error').hidden = true;
    syncLocation();
  } catch (error) {
    snapshot = undefined;
    console.error('Failed to load GPU rates', error);
    loadFailed = true;
    $('load-error').hidden = false;
    renderPending();
  } finally {
    $('retry').disabled = false;
  }
}

const charts = { index: new LineChart($('index-chart')), history: new LineChart($('history-chart')) };
bindControls();
setLanguage(storedLanguage());
syncLocation(false);
load();
