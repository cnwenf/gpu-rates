import assert from 'node:assert/strict';
import test from 'node:test';
import { benchmarkModels, segments } from '../public/data-view.mjs';

const observed = (date, sample = 4) => ({
  date, value: 2, sample, source: 'gpu-economy-history', segment: 'observed', cadence: 'weekly',
});
const reconstructed = (date) => ({
  ...observed(date), value: 1, source: 'skypilot-history', segment: 'reconstructed',
});
const line = (gpu, points, fields = {}) => ({ gpu, market: 'on_demand', points, ...fields });

test('benchmark models require multi-provider observed history and put mainstream GPUs first', () => {
  const weekly = [observed('2026-09-07'), observed('2026-09-14')];
  const models = benchmarkModels([
    line('new-gpu', weekly),
    line('b200', weekly),
    line('h100-sxm', weekly),
    line('individual-cloud', weekly, { provider: 'aws' }),
    line('spot-only', weekly, { market: 'spot' }),
    line('single-provider', weekly.map(point => ({ ...point, sample: 1 }))),
    line('catalog-only', [reconstructed('2026-08-24'), reconstructed('2026-08-31')]),
  ]);
  assert.deepEqual([...models.keys()], ['h100-sxm', 'b200', 'new-gpu']);
});

test('benchmark retains real weekly rates, source boundaries and gaps', () => {
  const models = benchmarkModels([line('h200', [
    observed('2026-09-28'), observed('2026-09-21', 1), observed('2026-09-07'),
    reconstructed('2026-08-31'), { ...observed('2026-09-14'), source: 'rental-archive' },
    { ...observed('2026-10-05'), value: 0 },
  ])]);
  const points = models.get('h200');
  assert.deepEqual(points.map(({ date, value }) => [date, value]), [
    ['2026-09-07', 2], ['2026-09-28', 2],
  ]);
  assert.deepEqual(segments(points).map(group => group.length), [1, 1]);
});

test('benchmark switches to daily medians of distinct provider lows when quotes are available', () => {
  const daily = (date, value, source = 'gpu-economy') => ({ date, value, source, cadence: 'daily' });
  const provider = (id, points, market = 'on_demand') => line('b300', points, { provider: id, market });
  const models = benchmarkModels([
    line('b300', [observed('2026-11-30'), observed('2026-12-07'), observed('2026-12-14')]),
    provider('a', [
      daily('2026-12-07', 4), daily('2026-12-07', 5),
      daily('2026-12-08', 2), daily('2026-12-09', 6),
    ]),
    provider('b', [
      daily('2026-12-07', 8, 'rental-prices'), daily('2026-12-09', 10, 'rental-prices'),
    ]),
    provider('c', [daily('2026-12-08', 1, 'rental-archive')]),
    provider('d', [{ ...daily('2026-12-08', 1), segment: 'reconstructed' }]),
    provider('e', [daily('2026-12-08', 1)], 'spot'),
  ]);
  const points = models.get('b300');
  assert.deepEqual(points.map(({ date, value, sample, cadence }) => [date, value, sample, cadence]), [
    ['2026-11-30', 2, 4, 'weekly'], ['2026-12-07', 6, 2, 'daily'], ['2026-12-09', 8, 2, 'daily'],
  ]);
  assert.deepEqual(points.at(-1).sources, ['gpu-economy', 'rental-prices']);
  assert.deepEqual(segments(points).map(group => group.length), [1, 1, 1]);
});
