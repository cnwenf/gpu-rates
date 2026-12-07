import unittest
from datetime import datetime, timezone
from unittest.mock import patch

from scripts import update

from scripts.update import (
    build_index, corrected_rental_kind, economy_quotes, merge_series, monthly_series,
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

    def test_reconstructed_index_stops_before_measured_index_starts(self):
        def row(day, price, providers=8):
            return {'week_start': day, 'usd_per_gpu_hour': price, 'providers': providers}
        data = {
            'series': [dict(row('2026-09-07', 4), vintage='provisional')],
            'historical_series': {'points': [row('2026-08-31', 5), row('2026-09-07', 6)]},
        }
        self.assertEqual(
            [(p['date'], p['value'], p['segment']) for p in build_index(data)['points']],
            [('2026-08-31', 5, 'reconstructed'), ('2026-09-07', 4, 'observed')],
        )

    def test_weekly_gpu_history_keeps_the_published_cheapest_quote_reference(self):
        link = 'https://github.com/skypilot-org/skypilot-catalog/blob/a123/catalog.csv'
        row = {
            'week_start': '2026-08-31', 'providers': 4, 'median_usd_per_gpu_hour': 4,
            'min_usd_per_gpu_hour': 2, 'min_provider': 'aws', 'min_source_url': link,
        }
        series, = update.economy_history({'models': [{'gpu_id': 'h100-sxm', 'series': [
            {'source': 'skypilot-catalog', 'weeks': [row]},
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

    def test_monthly_panel_keeps_h100_variants_separate_and_uses_real_observations(self):
        base = {
            'month': '2026-04', 'gpu': 'H100', 'form_factor': 'SXM', 'market': 'on_demand',
            'provider': 'aws', 'region': 'us-east-1', 'min_usd_per_gpu_hour': '4',
            'in_index': 'True', 'observation_type': 'catalog_snapshot', 'n_quotes': '2',
        }
        records = [
            base, dict(base, form_factor='PCIe', min_usd_per_gpu_hour='2'),
            dict(base, region='us-west-2', min_usd_per_gpu_hour='5', n_quotes='3'),
            dict(base, region='us-east-2', observation_type='effective_date_backfill', min_usd_per_gpu_hour='1'),
        ]
        result = monthly_series(records, '2025-12')
        self.assertEqual(
            [(item['gpu'], item['points'][0]['value'], item['points'][0]['sample']) for item in result],
            [('h100-pcie', 2, 2), ('h100-sxm', 4, 5)],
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
            'index': {'label': 'H100', 'unit': 'USD / GPU-hour', 'points': []},
            'sources': [
                {'id': 'gpu-economy', 'checked': '2026-12-07T10:00:00Z', 'state': 'ok'},
                {'id': 'rental-archive', 'state': 'ok'}, {'id': 'mittal-panel', 'state': 'ok'},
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
            patch.object(update, 'rental_feed', return_value=([rental], '2026-12-07T10:00:00Z')):
            result = update.refresh(previous, TODAY)
        cached = next(quote for quote in result['quotes'] if quote['provider'] == 'aws')
        self.assertEqual(cached['checked'], previous_quote['checked'])
        self.assertEqual(cached['status'], 'unconfirmed')

    def test_series_replaces_only_same_date_and_preserves_gaps(self):
        base = {'gpu': 'h100-sxm', 'provider': 'aws', 'market': 'on_demand'}
        old = dict(base, points=[{'date': '2026-01-01', 'value': 3}, {'date': '2026-03-01', 'value': 4}])
        new = dict(base, points=[{'date': '2026-03-01', 'value': 5}])
        merged, = merge_series([old], [new])
        self.assertEqual(merged['points'], [{'date': '2026-01-01', 'value': 3}, {'date': '2026-03-01', 'value': 5}])


if __name__ == '__main__':
    unittest.main()
