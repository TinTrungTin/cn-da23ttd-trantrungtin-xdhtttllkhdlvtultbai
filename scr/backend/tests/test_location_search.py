import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

import requests

from app.services import geocoding_service
from app.services.geocoding_service import (
    CACHE_TTL_SECONDS,
    _cache_get,
    _cache_set,
    get_geocoding_request_stats,
    search_location,
    search_locations,
    search_overpass_locations,
)
from app.services.location_service import search_verified_locations

from tests.support import OfflineTestCase


class LocationSearchTests(OfflineTestCase):
    def test_mysql_location_is_used_before_external_services(self):
        local = [{
            'location_id': 'VL-10',
            'name': 'Chùa Linh Phước',
            'category': 'sightseeing',
            'lat': 11.9442799,
            'lng': 108.4993994,
            'address': 'Đà Lạt',
            'destination': 'Đà Lạt',
            'source': 'OpenStreetMap - Nominatim',
            'verification_status': 'verified_mysql',
        }]

        with patch(
            'app.services.geocoding_service.'
            'search_verified_locations',
            return_value=local
        ) as local_mock, patch(
            'app.services.geocoding_service.geocode_city'
        ) as city_mock:
            first = search_locations(
                'Chùa Linh Phước',
                'Đà Lạt',
                'sightseeing',
            )
            second = search_locations(
                'Chùa Linh Phước',
                'Đà Lạt',
                'sightseeing',
            )

        self.assertEqual(first, local)
        self.assertEqual(second, local)
        local_mock.assert_called_once()
        city_mock.assert_not_called()

    def test_cache_expiration_removes_successful_entry(self):
        key = ('test-expiration', ('key',))
        with patch(
            'app.services.geocoding_service.time.monotonic',
            return_value=100
        ):
            _cache_set(key, ['result'])

        with patch(
            'app.services.geocoding_service.time.monotonic',
            return_value=100 + CACHE_TTL_SECONDS + 1
        ):
            self.assertIsNone(_cache_get(key))

    def test_search_stats_report_mysql_cache_and_nominatim(self):
        result = {
            'name': 'Chợ Cà Mau',
            'display_name': 'Chợ Cà Mau, Cà Mau, Việt Nam',
            'address': {'city': 'Cà Mau'},
            'lat': '9.1769',
            'lon': '105.1500',
            'category': 'tourism',
            'type': 'attraction',
        }

        get_geocoding_request_stats(reset=True)
        with patch(
            'app.services.geocoding_service.'
            'search_verified_locations',
            return_value=[]
        ), patch(
            'app.services.geocoding_service.geocode_city',
            return_value=(9.1769, 105.1500)
        ), patch(
            'app.services.geocoding_service.search_location',
            return_value=[result]
        ):
            search_locations(
                'Chợ Cà Mau',
                'Cà Mau',
                'sightseeing',
            )
            search_locations(
                'Chợ Cà Mau',
                'Cà Mau',
                'sightseeing',
            )

        stats = get_geocoding_request_stats()
        self.assertEqual(stats['search_requests'], 2)
        self.assertEqual(stats['mysql_lookups'], 1)
        self.assertEqual(stats['cache_hits'], 1)
        self.assertEqual(stats['locations_found'], 1)
        self.assertEqual(stats['locations_not_found'], 0)

    def test_unknown_location_falls_without_fake_coordinates(self):
        with patch(
            'app.services.geocoding_service.'
            'search_verified_locations',
            return_value=[]
        ), patch(
            'app.services.geocoding_service.geocode_city',
            return_value=(10.0, 105.0)
        ), patch(
            'app.services.geocoding_service.search_location',
            return_value=[]
        ), patch(
            'app.services.geocoding_service.'
            'search_overpass_locations',
            return_value=[]
        ):
            locations = search_locations(
                'Nhà hàng không tồn tại',
                'Cà Mau',
                'food',
            )

        self.assertEqual(locations, [])

    def test_mysql_search_filters_destination_and_category(self):
        rows = [
            SimpleNamespace(
                id=1,
                name='Chợ Cà Mau',
                normalized_name='cho ca mau',
                destination='Cà Mau',
                category='sightseeing',
                latitude=9.1769,
                longitude=105.1500,
                source='OpenStreetMap - Nominatim',
                address='Cà Mau',
                preferences='culture',
            ),
            SimpleNamespace(
                id=2,
                name='Chợ Cà Mau',
                normalized_name='cho ca mau',
                destination='Cần Thơ',
                category='sightseeing',
                latitude=10.0,
                longitude=105.8,
                source='OpenStreetMap - Nominatim',
                address='Cần Thơ',
                preferences='culture',
            ),
            SimpleNamespace(
                id=3,
                name='Nhà hàng Cà Mau',
                normalized_name='nha hang ca mau',
                destination='Cà Mau',
                category='food',
                latitude=9.18,
                longitude=105.15,
                source='OpenStreetMap - Nominatim',
                address='Cà Mau',
                preferences='local_food',
            ),
        ]
        fake_query = Mock()
        fake_query.all.return_value = rows
        fake_db = Mock()
        fake_db.query.return_value = fake_query

        with patch(
            'app.services.location_service.SessionLocal',
            return_value=fake_db
        ):
            locations = search_verified_locations(
                'Cho Ca Mau',
                'Ca Mau',
                'sightseeing',
            )

        self.assertEqual(len(locations), 1)
        self.assertEqual(locations[0]['location_id'], 'VL-1')
        self.assertEqual(locations[0]['destination'], 'Cà Mau')

    def test_nominatim_success_is_cached_by_location_search(self):
        result = {
            'name': 'Chợ Cà Mau',
            'display_name': 'Chợ Cà Mau, Cà Mau, Việt Nam',
            'address': {'city': 'Cà Mau'},
            'lat': '9.1769',
            'lon': '105.1500',
            'category': 'tourism',
            'type': 'attraction',
        }

        with patch(
            'app.services.geocoding_service.'
            'search_verified_locations',
            return_value=[]
        ), patch(
            'app.services.geocoding_service.geocode_city',
            return_value=(9.1769, 105.1500)
        ), patch(
            'app.services.geocoding_service.search_location',
            return_value=[result]
        ) as search_mock:
            first = search_locations(
                'Chợ Cà Mau',
                'Cà Mau',
                'sightseeing',
            )
            second = search_locations(
                'Chợ Cà Mau',
                'Cà Mau',
                'sightseeing',
            )

        self.assertEqual(first, second)
        self.assertEqual(len(first), 1)
        self.assertEqual(search_mock.call_count, 1)

    def test_different_province_result_is_rejected(self):
        wrong_result = {
            'name': 'Chợ Cà Mau',
            'display_name': 'Chợ Cà Mau, Cần Thơ, Việt Nam',
            'address': {'city': 'Cần Thơ'},
            'lat': '10.0',
            'lon': '105.0',
            'category': 'amenity',
            'type': 'marketplace',
        }

        with patch(
            'app.services.geocoding_service.'
            'search_verified_locations',
            return_value=[]
        ), patch(
            'app.services.geocoding_service.geocode_city',
            return_value=(9.1769, 105.1500)
        ), patch(
            'app.services.geocoding_service.search_location',
            return_value=[wrong_result]
        ), patch(
            'app.services.geocoding_service.'
            'search_overpass_locations',
            return_value=[]
        ):
            locations = search_locations(
                'Chợ Cà Mau',
                'Cà Mau',
                'sightseeing',
            )

        self.assertEqual(locations, [])

    def test_missing_address_uses_display_name_to_verify_region(self):
        result = {
            'name': 'Chợ Cà Mau',
            'lat': '9.1769',
            'lon': '105.1500',
            'category': 'amenity',
            'type': 'marketplace',
        }
        with (
            patch(
                'app.services.geocoding_service.search_verified_locations',
                return_value=[],
            ),
            patch(
                'app.services.geocoding_service.geocode_city',
                return_value=(9.1769, 105.1500),
            ),
            patch(
                'app.services.geocoding_service.search_location',
                return_value=[result],
            ),
            patch(
                'app.services.geocoding_service.search_overpass_locations',
                return_value=[],
            ),
        ):
            result['display_name'] = 'Chợ Cà Mau, Việt Nam'
            self.assertEqual(
                search_locations('Chợ Cà Mau', 'Cà Mau', 'sightseeing'),
                [],
            )

            result['display_name'] = 'Chợ Cà Mau, Cà Mau, Việt Nam'
            locations = search_locations('Chợ Cà Mau', 'Cà Mau', 'sightseeing')

        self.assertEqual(len(locations), 1)
        self.assertIsNone(locations[0]['address'])
        self.assertEqual(
            (locations[0]['lat'], locations[0]['lng']),
            (9.1769, 105.1500),
        )
        self.assertEqual(locations[0]['source'], 'OpenStreetMap - Nominatim')

    def test_nominatim_429_and_503_are_retried_without_caching_error(self):
        for status in (429, 503):
            with self.subTest(status=status):
                query = f'api error {status}'
                error_response = Mock()
                error_response.status_code = status
                error_response.headers = {}
                error_response.raise_for_status.side_effect = (
                    requests.HTTPError(response=error_response)
                )

                with patch(
                    'app.services.geocoding_service.requests.get',
                    return_value=error_response
                ) as request_mock, patch(
                    'app.services.geocoding_service.time.sleep'
                ):
                    first = search_location(query)
                    second = search_location(query)

                self.assertEqual(first, [])
                self.assertEqual(second, [])
                self.assertEqual(request_mock.call_count, 4)

    def test_overpass_exact_name_result_is_accepted_with_source(self):
        response = Mock()
        response.raise_for_status.return_value = None
        response.json.return_value = {
            'elements': [{
                'type': 'node',
                'lat': 9.18,
                'lon': 105.15,
                'tags': {
                    'name': 'Chợ Cà Mau',
                    'amenity': 'marketplace',
                    'addr:street': 'Đường X',
                    'addr:city': 'Cà Mau',
                },
            }]
        }

        with patch(
            'app.services.geocoding_service.requests.post',
            return_value=response,
        ):
            locations = search_overpass_locations(
                'Chợ Cà Mau',
                9.1800,
                105.1500,
                'sightseeing',
                radius=80000,
            )

        self.assertEqual(len(locations), 1)
        self.assertEqual(locations[0]['name'], 'Chợ Cà Mau')
        self.assertEqual(
            locations[0]['source'],
            'OpenStreetMap - Overpass'
        )
        self.assertEqual(locations[0]['address'], 'Đường X, Cà Mau')

    def test_timeout_is_retried_and_not_cached(self):
        get_geocoding_request_stats(reset=True)
        with patch(
            'app.services.geocoding_service.requests.get',
            side_effect=requests.Timeout
        ) as request_mock, patch(
            'app.services.geocoding_service.time.sleep'
        ):
            first = search_location('timeout query')
            second = search_location('timeout query')

        self.assertEqual(first, [])
        self.assertEqual(second, [])
        self.assertEqual(request_mock.call_count, 4)

    def test_overpass_unavailable_returns_no_fake_coordinates(self):
        query = ('Địa điểm không tồn tại', 10.0, 105.0, 'sightseeing')
        with patch(
            'app.services.geocoding_service.requests.post',
            side_effect=requests.Timeout,
        ) as request_mock, patch(
            'app.services.geocoding_service.time.sleep'
        ):
            self.assertEqual(search_overpass_locations(*query), [])
            self.assertEqual(request_mock.call_count, 2)
            self.assertEqual(search_overpass_locations(*query), [])
            self.assertEqual(request_mock.call_count, 4)
            self.assertEqual(search_overpass_locations(*query), [])
            self.assertEqual(request_mock.call_count, 4)

    def test_duplicate_normalized_queries_are_not_sent_twice(self):
        with patch(
            'app.services.geocoding_service.'
            'search_verified_locations',
            return_value=[]
        ), patch(
            'app.services.geocoding_service.geocode_city',
            return_value=(9.1769, 105.1500)
        ), patch(
            'app.services.geocoding_service.search_location',
            return_value=[]
        ) as search_mock, patch(
            'app.services.geocoding_service.'
            'search_overpass_locations',
            return_value=[]
        ):
            search_locations(
                'Nhà hàng A',
                'Cà Mau',
                'food',
            )

        queries = [
            call.args[0]
            for call in search_mock.call_args_list
        ]
        normalized = [
            query.casefold().strip()
            for query in queries
        ]
        self.assertEqual(len(normalized), len(set(normalized)))

    def test_wrong_place_type_is_rejected(self):
        hotel = {
            'name': 'Khách sạn A',
            'display_name': 'Khách sạn A, Cà Mau, Việt Nam',
            'address': {'city': 'Cà Mau'},
            'lat': '9.1769',
            'lon': '105.1500',
            'category': 'tourism',
            'type': 'hotel',
        }
        with patch(
            'app.services.geocoding_service.'
            'search_verified_locations',
            return_value=[]
        ), patch(
            'app.services.geocoding_service.geocode_city',
            return_value=(9.1769, 105.1500)
        ), patch(
            'app.services.geocoding_service.search_location',
            return_value=[hotel]
        ), patch(
            'app.services.geocoding_service.'
            'search_overpass_locations',
            return_value=[]
        ):
            locations = search_locations(
                'Khách sạn A',
                'Cà Mau',
                'sightseeing',
            )

        self.assertEqual(locations, [])

    def test_repeated_hotel_uses_geocoding_cache(self):
        hotel = {
            'name': 'Khách sạn A',
            'display_name': 'Khách sạn A, Cà Mau, Việt Nam',
            'address': {'city': 'Cà Mau'},
            'lat': '9.1769',
            'lon': '105.1500',
            'category': 'tourism',
            'type': 'hotel',
        }
        with patch(
            'app.services.geocoding_service.'
            'search_verified_locations',
            return_value=[]
        ), patch(
            'app.services.geocoding_service.geocode_city',
            return_value=(9.1769, 105.1500)
        ), patch(
            'app.services.geocoding_service.search_location',
            return_value=[hotel]
        ) as search_mock:
            first = search_locations(
                'Khách sạn A',
                'Cà Mau',
                'accommodation',
            )
            second = search_locations(
                'Khách sạn A',
                'Cà Mau',
                'accommodation',
            )

        self.assertEqual(first, second)
        self.assertEqual(search_mock.call_count, 1)

    def test_accentless_restaurant_name_is_supported(self):
        restaurant = {
            'name': 'Nhà hàng Phở 24',
            'display_name': (
                'Nhà hàng Phở 24, Cà Mau, Việt Nam'
            ),
            'address': {'city': 'Cà Mau'},
            'lat': '9.1769',
            'lon': '105.1500',
            'category': 'amenity',
            'type': 'restaurant',
        }
        with patch(
            'app.services.geocoding_service.'
            'search_verified_locations',
            return_value=[]
        ), patch(
            'app.services.geocoding_service.geocode_city',
            return_value=(9.1769, 105.1500)
        ), patch(
            'app.services.geocoding_service.search_location',
            return_value=[restaurant]
        ):
            locations = search_locations(
                'Nha hang Pho 24',
                'Cà Mau',
                'food',
            )

        self.assertEqual(len(locations), 1)
        self.assertEqual(locations[0]['lat'], 9.1769)

    def test_transit_result_outside_region_is_rejected(self):
        wrong_region = {
            'name': 'Sân bay Cần Thơ',
            'display_name': (
                'Sân bay Cần Thơ, Đà Lạt, Lâm Đồng, Việt Nam'
            ),
            'address': {'city': 'Đà Lạt'},
            'lat': '11.9402416',
            'lon': '108.4375758',
            'category': 'aeroway',
            'type': 'aerodrome',
        }
        with patch(
            'app.services.geocoding_service.'
            'search_verified_locations',
            return_value=[]
        ), patch(
            'app.services.geocoding_service.geocode_city',
            return_value=(10.0362046, 105.7872656)
        ), patch(
            'app.services.geocoding_service.search_location',
            return_value=[wrong_region]
        ), patch(
            'app.services.geocoding_service.'
            'search_overpass_locations',
            return_value=[]
        ):
            locations = search_locations(
                'Sân bay Cần Thơ',
                'Đà Lạt',
                'transport',
                region='Cần Thơ',
            )

        self.assertEqual(locations, [])


class OverpassCircuitBreakerTests(OfflineTestCase):

    def setUp(self):
        super().setUp()
        self.service = geocoding_service
        self.endpoint = "https://test-overpass.invalid/api"

    def test_circuit_opens_after_two_failures(self):
        self.service._overpass_record_failure(
            self.endpoint
        )

        self.assertFalse(
            self.service._overpass_circuit_is_open(
                self.endpoint
            )
        )

        self.service._overpass_record_failure(
            self.endpoint
        )

        self.assertTrue(
            self.service._overpass_circuit_is_open(
                self.endpoint
            )
        )

    def test_circuit_blocks_external_request(self):
        for _ in range(2):
            self.service._overpass_record_failure(
                self.endpoint
            )

        with patch(
            "app.services.geocoding_service.requests.post"
        ) as request_mock:

            with self.assertRaises(
                requests.ConnectionError
            ):
                self.service._request_overpass(
                    self.endpoint,
                    "test query"
                )

            request_mock.assert_not_called()

    def test_circuit_closes_after_cooldown(self):
        with patch(
            "app.services.geocoding_service.time.monotonic",
            return_value=100
        ):
            for _ in range(2):
                self.service._overpass_record_failure(
                    self.endpoint
                )

        with patch(
            "app.services.geocoding_service.time.monotonic",
            return_value=161
        ):
            self.assertFalse(
                self.service._overpass_circuit_is_open(
                    self.endpoint
                )
            )

    def test_success_resets_failure_state(self):
        self.service._overpass_record_failure(
            self.endpoint
        )

        self.service._overpass_record_success(
            self.endpoint
        )

        self.service._overpass_record_failure(
            self.endpoint
        )

        self.assertFalse(
            self.service._overpass_circuit_is_open(
                self.endpoint
            )
        )


class NominatimRetryTests(OfflineTestCase):

    service = geocoding_service

    def test_retry_after_seconds(self):
        response = Mock()
        response.headers = {"Retry-After": "120"}

        delay = self.service._retry_delay_seconds(
            response, float("inf")
        )

        self.assertEqual(delay, 120)

    def test_retry_after_invalid_value(self):
        response = Mock()
        response.headers = {"Retry-After": "invalid"}

        delay = self.service._retry_delay_seconds(
            response, 4
        )

        self.assertEqual(delay, 0)

    def test_retry_after_negative_value(self):
        response = Mock()
        response.headers = {"Retry-After": "-10"}

        delay = self.service._retry_delay_seconds(
            response, 4
        )

        self.assertEqual(delay, 0)

    def test_retry_after_http_date(self):
        from datetime import datetime, timezone, timedelta
        from email.utils import format_datetime

        response = Mock()

        future = (
            datetime.now(timezone.utc)
            + timedelta(seconds=120)
        )

        response.headers = {
            "Retry-After": format_datetime(
                future, usegmt=True
            )
        }

        delay = self.service._retry_delay_seconds(
            response, float("inf")
        )

        self.assertGreater(delay, 0)
        self.assertLessEqual(delay, 120)

    def test_cooldown_blocks_request(self):
        with patch.object(
            self.service,
            "last_request_monotonic",
            160.0
        ), patch.object(
            self.service.time,
            "monotonic",
            return_value=100.0
        ), patch.object(
            self.service.requests,
            "get"
        ) as request_mock, patch.object(
            self.service.time,
            "sleep"
        ) as sleep_mock:

            result = self.service.search_location(
                "Nominatim cooldown test"
            )

            self.assertEqual(result, [])
            request_mock.assert_not_called()
            sleep_mock.assert_not_called()


if __name__ == '__main__':
    unittest.main()
