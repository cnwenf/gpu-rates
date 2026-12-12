import gzip
import json
import unittest
from datetime import datetime, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from scripts import update

from scripts.update import (
    build_index, corrected_rental_kind, economy_quotes, merge_series,
    observe_quotes, rental_quotes, timestamp,
)

TODAY = datetime(2026, 12, 7, 17, tzinfo=timezone.utc)


class UpdateTests(unittest.TestCase):
    def test_timestamp_preserves_utc_date_and_accepts_sub_microsecond_precision(self):
        self.assertEqual(
            timestamp('2026-12-05T08:47:02.78755293Z'),
            datetime(2026, 12, 5, 8, 47, 2, 787552, timezone.utc),
        )
        self.assertEqual(timestamp('2026-12-05'), datetime(2026, 12, 5, tzinfo=timezone.utc))

    def test_economy_preserves_market_and_last_confirmation(self):
        base = {
            'provider_id': 'azure', 'gpu_id': 'h100-sxm', 'market': 'reserved_1y',
            'region': 'East US', 'instance': 'ND H100', 'usd_per_gpu_hour': 3.99,
            'source_url': 'https://example.com/rates', 'gpu_count': 8,
            'price_scope': 'instance', 'listed_price_usd_hour': 31.92,
            'listed_unit': 'per_node', 'min_commitment': '1 year',
            'scraped_at': '2026-12-07T10:00:00Z',
            'last_confirmed_at': '2026-12-03T10:00:00Z', 'status': 'live',
        }
        quote, = economy_quotes({'prices': [base, dict(base, usd_per_gpu_hour='NaN')]}, TODAY)
        self.assertEqual(
            (quote['checked'], quote['status'], quote['market'], quote['gpuCount'], quote['listedPrice']),
            ('2026-12-03T10:00:00Z', 'unconfirmed', 'reserved_1y', 8, 31.92),
        )

    def test_index_uses_direct_observations_only(self):
        def row(day, price, providers=8):
            return {'week_start': day, 'usd_per_gpu_hour': price, 'providers': providers}
        data = {
            'series': [dict(row('2026-09-07', 4), vintage='provisional')],
            'historical_series': {'points': [row('2026-08-31', 5), row('2026-09-07', 6)]},
        }
        self.assertEqual(
            [(p['date'], p['value'], p['segment']) for p in build_index(data)['points']],
            [('2026-09-07', 4, 'observed')],
        )

    def test_weekly_gpu_history_keeps_the_published_cheapest_quote_reference(self):
        link = 'https://github.com/skypilot-org/skypilot-catalog/blob/a123/catalog.csv'
        row = {
            'week_start': '2026-08-31', 'providers': 4, 'median_usd_per_gpu_hour': 4,
            'min_usd_per_gpu_hour': 2, 'min_provider': 'aws', 'min_source_url': link,
        }
        series, = update.economy_history({'models': [{'gpu_id': 'h100-sxm', 'series': [
            {'source': 'skypilot-catalog', 'weeks': [dict(row, week_start='2026-08-24')]},
            {'source': 'gpueconomy', 'weeks': [row]},
        ]}]})
        point, = series['points']
        self.assertEqual(point['value'], 4)
        self.assertEqual(point['lowestQuote'], {'value': 2, 'provider': 'aws', 'url': link})

    def test_historical_points_do_not_reuse_stale_offers_or_fill_days(self):
        base = {
            'gpu': 'h100-sxm', 'provider': 'aws', 'market': 'on_demand', 'status': 'live',
            'checked': '2026-12-07T10:00:00Z', 'dataset': 'gpu-economy', 'price': 4,
        }
        points = observe_quotes([
            base, dict(base, price=5), dict(base, price=1, status='stopped'),
            dict(base, price=2, checked='2026-12-06T10:00:00Z'),
            dict(base, price=1, market='spot'),
        ], '2026-12-07')
        self.assertEqual(
            [(item['market'], item['points'][0]['value'], item['points'][0]['sample']) for item in points if 'provider' in item],
            [('on_demand', 4, 2), ('spot', 1, 1)],
        )

    def test_rental_keeps_published_commitment_and_exact_node_size(self):
        snapshot = {
            'date': '2026-12-07', 'offers': [{
                'provider': 'runpod', 'gpu': 'h100-sxm', 'kind': 'reserved', 'usd_hr': 2.1,
                'source_url': 'https://example.com/rates', 'fetched_at': '2026-12-07T10:02:03.07Z',
                'min_gpus': 8, 'commitment': {'type': 'term', 'months': 1, 'payment': 'Monthly billing'},
            }],
        }
        quote, = rental_quotes(snapshot, [], TODAY)
        self.assertEqual((quote['minCommitment'], quote['gpuCount']), ('Monthly billing', 8))

    def test_rental_errata_filter_price_and_change_market(self):
        snapshot = {'date': '2026-10-07', 'generated_at': '2026-10-07T12:00:00Z'}
        offer = {'kind': 'secure', 'provider': 'lium', 'gpu': 'h100-sxm', 'usd_hr': 1.5}
        rule = {
            'provider': 'lium', 'kinds': ['secure'], 'gpus': '*',
            'from': '2026-10-05', 'to': '9999-12-31',
            'usd_hr': 1.5, 'action': 'reclassify-marketplace',
        }
        self.assertEqual(corrected_rental_kind(offer, snapshot, [rule]), 'marketplace')
        self.assertEqual(corrected_rental_kind(dict(offer, usd_hr=1.6), snapshot, [rule]), 'secure')
        self.assertIsNone(corrected_rental_kind(offer, snapshot, [dict(rule, action='exclude')]))

    def test_malformed_primary_feed_uses_cached_quotes_with_a_stale_status(self):
        previous_quote = {
            'gpu': 'h100-sxm', 'provider': 'aws', 'market': 'on_demand', 'price': 4,
            'checked': '2026-12-07T10:00:00Z', 'status': 'live', 'dataset': 'gpu-economy',
            'source': 'https://example.com/rates',
        }
        previous = {
            'updated': '2026-12-07T10:00:00Z', 'quotes': [previous_quote],
            'index': {'label': 'H100', 'unit': 'USD / GPU-hour', 'points': [
                {'date': '2026-08-31', 'value': 5, 'source': 'skypilot-history', 'segment': 'reconstructed'},
                {'date': '2026-09-07', 'value': 4, 'source': 'gpu-economy-history', 'segment': 'observed'},
            ]},
            'series': [{'gpu': 'h100-sxm', 'provider': 'aws', 'market': 'on_demand', 'points': [
                {'date': '2026-07-01', 'value': 5, 'source': 'mittal-panel'},
                {'date': '2026-12-01', 'value': 3, 'source': 'rental-archive'},
            ]}],
            'sources': [
                {'id': 'gpu-economy', 'checked': '2026-12-07T10:00:00Z', 'state': 'ok'},
                {'id': 'rental-archive', 'state': 'ok'},
            ],
        }
        def inputs(name, _):
            if name == 'prices':
                return {'prices': [{}], 'data_updated_at': '2026-12-07T11:00:00Z'}
            raise ValueError('fixture feed unavailable')
        rental = {'gpu': 'a10', 'provider': 'lambda', 'market': 'on_demand', 'price': 2,
                  'checked': '2026-12-07T10:00:00Z', 'status': 'live', 'dataset': 'rental-prices',
                  'source': 'https://example.net/rates'}
        with patch.object(update, 'economy_feed', side_effect=inputs), \
            patch.object(update, 'rental_feed', return_value=([rental], '2026-12-07T10:00:00Z')), \
            patch.object(update, 'rental_archive_day', side_effect=ValueError('fixture archive unavailable')):
            result = update.refresh(previous, TODAY)
        cached = next(quote for quote in result['quotes'] if quote['provider'] == 'aws')
        self.assertEqual(cached['checked'], previous_quote['checked'])
        self.assertEqual(cached['status'], 'unconfirmed')
        self.assertEqual([point['date'] for point in result['index']['points']], ['2026-09-07'])
        self.assertEqual([point['date'] for line in result['series'] if line.get('provider') == 'aws'
                          for point in line['points']], ['2026-12-01'])

    def test_archive_keeps_separate_collections_and_survives_a_failed_refresh(self):
        time = '2026-12-07T12:00:00Z'
        quote = {'gpu': 'h100-sxm', 'provider': 'aws', 'market': 'on_demand', 'price': 3,
                 'checked': time, 'status': 'live', 'dataset': 'rental-prices',
                 'source': 'https://example.com/rates'}
        with TemporaryDirectory() as directory:
            archive = Path(directory)
            with patch.object(update, 'economy_feed', side_effect=ValueError('offline')), \
                patch.object(update, 'historical_rental', side_effect=ValueError('offline')), \
                patch.object(update, 'rental_feed', return_value=([quote], time)):
                with self.assertRaises(ValueError):
                    update.refresh({}, TODAY, archive_dir=archive)
            captured, = archive.glob('2026-12-07/*.json.gz')
            original = captured.read_bytes()
            update.archive_observations(archive, TODAY, {'rental': ([{'price': 2}], time)})
            self.assertEqual(captured.read_bytes(), original)
            self.assertEqual(len(list(archive.glob('2026-12-07/*.json.gz'))), 2)
            with gzip.open(captured, 'rt') as handle:
                self.assertEqual(json.load(handle)['sources']['rental-prices']['quotes'], [quote])

    def test_series_replaces_only_same_date_and_preserves_gaps(self):
        base = {'gpu': 'h100-sxm', 'provider': 'aws', 'market': 'on_demand'}
        old = dict(base, points=[{'date': '2026-01-01', 'value': 3}, {'date': '2026-03-01', 'value': 4}])
        new = dict(base, points=[{'date': '2026-03-01', 'value': 5}])
        merged, = merge_series([old], [new])
        self.assertEqual(merged['points'], [{'date': '2026-01-01', 'value': 3}, {'date': '2026-03-01', 'value': 5}])

    def test_refresh_recovers_a_missed_daily_snapshot_and_keeps_its_observation_date(self):
        today = '2026-12-07T10:00:00Z'
        yesterday = '2026-12-06T10:00:00Z'
        b300 = {
            'gpu': 'b300', 'provider': 'runpod', 'market': 'on_demand', 'status': 'live',
            'dataset': 'rental-prices', 'price': 10, 'source': 'https://example.com/rates',
        }
        previous = {
            'updated': '2026-12-05T10:00:00Z',
            'index': {'points': [{'date': '2026-11-30', 'value': 4, 'source': 'gpu-economy-history'}]},
            'sources': [{'id': 'rental-archive', 'state': 'ok'}],
        }
        with patch.object(update, 'economy_feed', side_effect=ValueError('fixture feed unavailable')), \
            patch.object(update, 'rental_feed', return_value=([dict(b300, checked=today)], today)), \
            patch.object(update, 'rental_archive_day',
                         return_value=([dict(b300, checked=yesterday)], yesterday)) as archive:
            result = update.refresh(previous, TODAY)
            archive.assert_called_once_with('2026-12-06', TODAY)
            archive.reset_mock()
            update.refresh(result, TODAY)
            archive.assert_not_called()
        line = next(item for item in result['series'] if item.get('provider') == 'runpod')
        self.assertEqual([(point['date'], point['cadence']) for point in line['points']], [
            ('2026-12-06', 'daily'), ('2026-12-07', 'daily'),
        ])
        self.assertEqual(result['updated'], today)

    def test_benchmark_freezes_provider_and_source_and_requires_full_daily_coverage(self):
        start = datetime(2026, 12, 1, 10, tzinfo=timezone.utc)

        def collect(archive, day, rental, economy):
            now = start.replace(day=day)
            checked = update.iso_utc(now)

            def rows(prices):
                return [
                    {'gpu': 'b300', 'provider': provider, 'market': 'on_demand',
                     'status': 'live', 'price': price, 'checked': checked,
                     'source': 'https://example.com/rates'}
                    for provider, price in prices
                ]

            update.archive_observations(archive, now, {
                'rental': (rows(rental), checked), 'prices': (rows(economy), checked),
            })
            return now

        with TemporaryDirectory() as directory:
            archive = Path(directory) / 'archive'
            collect(archive, 1, [('a', 5), ('a', 8), ('b', 9), ('c', 1)], [])
            collect(archive, 2, [('a', 5), ('b', 9)], [])
            now = collect(archive, 3, [('a', 5), ('b', 9), ('d', 30)], [])
            first = update.update_benchmarks({}, archive, now)
            collect(archive, 4, [('a', 5), ('d', 30)], [('b', 100), ('a', 100)])
            now = collect(archive, 5, [('a', 5), ('b', 11), ('d', 30)], [])
            panel = update.update_benchmarks(first, archive, now)['b300']

        self.assertEqual(panel['source'], 'rental-prices')
        self.assertEqual(panel['providers'], ['a', 'b'])
        self.assertEqual(
            [(point['date'], point['value'], point['sample']) for point in panel['points']],
            [('2026-12-01', 7, 2), ('2026-12-02', 7, 2), ('2026-12-03', 7, 2), ('2026-12-05', 8, 2)],
        )
        self.assertEqual(panel['points'][0]['lowestQuote']['provider'], 'a')


if __name__ == '__main__':
    unittest.main()
