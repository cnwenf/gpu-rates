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
    ['2026-08-31', 1], ['2026-09-07', 2], ['2026-09-28', 2],
  ]);
  assert.deepEqual(segments(points).map(group => group.length), [1, 1, 1]);
});
