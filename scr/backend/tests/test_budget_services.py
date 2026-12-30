import copy
import json
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, call, patch

import requests

from app.main import SaveInput, TripInput, create_itinerary
from app.services.ai_service import finalize
from app.services.budget_optimizer import (
    build_budget_optimization,
    calculate_optimized_budget,
)
from app.services.budget_service import (
    PRICE_RANGES,
    calculate_budget_status,
    calculate_reserve,
    estimate_food_cost,
    estimate_hotel_cost,
    estimate_sightseeing_cost,
    estimate_transport_cost,
    estimate_transport_cost_details,
)
from app.services.destination_price_service import (
    destination_from_text,
    get_accommodation_price,
    get_attraction_price_for_activity,
    get_destination_prices,
)
from app.services.geocoding_service import (
    geocode_city,
    geocode_location_with_source,
    normalize_text,
    result_matches_destination,
    search_location,
)
from app.services.maps_service import route_summary
from app.services.location_service import (
    find_verified_location,
    find_verified_location_by_id,
    get_location_catalog,
)

from tests.support import OfflineTestCase


class BudgetServiceTests(OfflineTestCase):
    def test_food_and_hotel_estimates_scale_by_people_and_nights(self):
        self.assertEqual(estimate_food_cost('breakfast', 2), 120000)
        self.assertEqual(estimate_food_cost('snack', 4), 240000)
        self.assertEqual(estimate_hotel_cost(1, 2), 1700000)
        self.assertEqual(estimate_hotel_cost(2, 2), 1700000)
        self.assertEqual(estimate_hotel_cost(4, 2), 3400000)
        self.assertEqual(estimate_hotel_cost(6, 2), 5100000)
        self.assertEqual(estimate_hotel_cost(2, 0), 0)

    def test_reserve_rates_and_budget_boundaries(self):
        self.assertEqual(calculate_reserve(100000, 'economy'), 10000)
        self.assertEqual(calculate_reserve(100000, 'standard'), 12000)
        self.assertEqual(calculate_reserve(100000, 'premium'), 15000)
        self.assertTrue(calculate_budget_status(100, 101)['within_budget'])
        self.assertTrue(calculate_budget_status(100, 100)['within_budget'])
        over = calculate_budget_status(101, 100)
        self.assertFalse(over['within_budget'])
        self.assertEqual(over['exceeded'], 1)

    def test_rejects_non_finite_or_negative_amounts(self):
        for value in (-1, float('nan'), float('inf')):
            with self.subTest(value=value):
                with self.assertRaises(ValueError):
                    calculate_reserve(value)
                with self.assertRaises(ValueError):
                    calculate_budget_status(value, 100)

        self.assertIsNone(estimate_transport_cost(float('nan'), 2, 'driving'))
        self.assertIsNone(estimate_transport_cost(float('inf'), 2, 'driving'))
        self.assertIsNone(estimate_transport_cost(-1, 2, 'driving'))

    def test_transport_estimates_do_not_claim_unsupported_modes(self):
        self.assertEqual(estimate_transport_cost(10, 2, 'walking'), 0)
        self.assertIsNone(estimate_transport_cost(10, 2, 'flight'))
        with self.assertRaises(ValueError):
            estimate_food_cost('lunch', 0)

    def test_transport_modes_use_vehicle_or_person_pricing(self):
        driving = estimate_transport_cost_details(
            200, 2, 'driving', days=3
        )
        self.assertEqual(driving['estimated_cost'], 820000)
        self.assertEqual(driving['cost_details']['vehicle_count'], 1)

        motorbike = estimate_transport_cost_details(
            100, 2, 'motorbike', days=1
        )
        self.assertEqual(motorbike['estimated_cost'], 70000)
        self.assertEqual(motorbike['cost_details']['vehicle_count'], 1)

        taxi = estimate_transport_cost_details(
            100, 5, 'taxi', days=1
        )
        self.assertEqual(taxi['estimated_cost'], 3000000)
        self.assertEqual(taxi['cost_details']['vehicle_count'], 2)

        bus = estimate_transport_cost_details(
            100, 2, 'bus', days=1
        )
        self.assertEqual(bus['estimated_cost'], 240000)
        self.assertEqual(bus['cost_details']['quantity'], 2)

        train = estimate_transport_cost_details(
            100, 2, 'train', days=1
        )
        self.assertEqual(train['estimated_cost'], 300000)
        self.assertEqual(train['cost_details']['unit_price'], 150000)

    def test_sightseeing_estimate_is_limited_to_named_trang_an_boat_trip(self):
        activity = {
            'activity': 'Đi thuyền tham quan',
            'location': 'Tràng An, Ninh Bình'
        }
        self.assertEqual(
            estimate_sightseeing_cost(activity, 2, 'standard'),
            500000
        )
        self.assertIsNone(estimate_sightseeing_cost({
            'activity': 'Đi cáp treo tham quan',
            'location': 'Một địa điểm khác'
        }, 2, 'standard'))


class MapDataTests(OfflineTestCase):
    def test_vietnamese_name_normalization(self):
        self.assertEqual(
            normalize_text('Tràng An, Ninh Bình'),
            'trang an ninh binh'
        )
        self.assertEqual(
            normalize_text('Đà Lạt'),
            'da lat'
        )

    def test_destination_region_filter_rejects_wrong_province(self):
        wrong = {
            'display_name': 'Khách sạn Trùng Tên, Đà Nẵng, Việt Nam',
            'address': {'province': 'Đà Nẵng'},
        }
        right = {
            'display_name': 'Khách sạn Trùng Tên, Đà Lạt, Lâm Đồng, Việt Nam',
            'address': {'province': 'Lâm Đồng', 'city': 'Đà Lạt'},
        }
        self.assertFalse(
            result_matches_destination(wrong, 'Đà Lạt')
        )
        self.assertTrue(
            result_matches_destination(right, 'Đà Lạt')
        )

    def test_verified_location_accepts_accent_and_alias_mismatch(self):
        fake_location = SimpleNamespace(
            name='Khách sạn Tràng An',
            destination='Ninh Binh',
            latitude=20.25,
            longitude=105.97,
        )
        fake_query = Mock()
        fake_query.filter.return_value.all.return_value = [fake_location]
        fake_db = Mock()
        fake_db.query.return_value = fake_query

        with patch(
            'app.services.location_service.SessionLocal',
            return_value=fake_db
        ):
            coordinates = find_verified_location(
                'Khach san Trang An',
                'Ninh Bình'
            )

        self.assertEqual(coordinates, (20.25, 105.97))
        fake_db.close.assert_called_once()

    def test_location_catalog_filters_category_and_destination(self):
        rows = [
            SimpleNamespace(
                id=1,
                name='Đà Lạt',
                normalized_name='da lat',
                destination='Đà Lạt',
                category='destination',
                latitude=11.94,
                longitude=108.43,
                source='OpenStreetMap',
                address=None,
                preferences=None,
            ),
            SimpleNamespace(
                id=2,
                name='Hồ Xuân Hương',
                normalized_name='ho xuan huong',
                destination='Đà Lạt',
                category='sightseeing',
                latitude=11.94,
                longitude=108.44,
                source='OpenStreetMap',
                address='Đà Lạt',
                preferences='nature',
            ),
            SimpleNamespace(
                id=3,
                name='Malibu Hotel',
                normalized_name='malibu hotel',
                destination='Vũng Tàu',
                category='accommodation',
                latitude=10.34,
                longitude=107.09,
                source='OpenStreetMap',
                address='Vũng Tàu',
                preferences='accommodation',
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
            catalog = get_location_catalog(
                'Da Lat',
                category='sightseeing',
                preferences=['nature'],
            )

        self.assertEqual(
            [item['location_id'] for item in catalog],
            ['VL-2']
        )
        self.assertEqual(catalog[0]['address'], 'Đà Lạt')

    def test_location_id_lookup_validates_destination_and_category(self):
        row = SimpleNamespace(
            id=2,
            name='Hồ Xuân Hương',
            normalized_name='ho xuan huong',
            destination='Đà Lạt',
            category='sightseeing',
            latitude=11.94,
            longitude=108.44,
            source='OpenStreetMap',
            address='Đà Lạt',
            preferences='nature',
        )
        fake_query = Mock()
        fake_query.filter.return_value.first.return_value = row
        fake_db = Mock()
        fake_db.query.return_value = fake_query

        with patch(
            'app.services.location_service.SessionLocal',
            return_value=fake_db
        ):
            location = find_verified_location_by_id(
                'VL-2',
                'Da Lat',
                'sightseeing',
            )
            wrong_category = find_verified_location_by_id(
                'VL-2',
                'Da Lat',
                'food',
            )

        self.assertEqual(location['location_id'], 'VL-2')
        self.assertIsNone(wrong_category)

    def test_nominatim_success_is_cached_timeout_is_retried(self):
        success_response = Mock()
        success_response.raise_for_status.return_value = None
        success_response.json.return_value = [{
            'lat': '20.25',
            'lon': '105.97',
            'display_name': 'Địa điểm Ninh Bình',
        }]

        query = 'Dia diem cache test Ninh Binh'
        with patch(
            'app.services.geocoding_service.requests.get',
            return_value=success_response
        ) as request_mock:
            first = search_location(query)
            second = search_location(query)

        self.assertEqual(first, second)
        request_mock.assert_called_once()

        timeout_query = 'Dia diem timeout retry Ninh Binh'
        with (
            patch(
                'app.services.geocoding_service.requests.get',
                side_effect=requests.Timeout,
            ) as timeout_mock,
            patch('app.services.geocoding_service.time.sleep') as sleep_mock,
        ):
            self.assertEqual(search_location(timeout_query), [])
            self.assertEqual(search_location(timeout_query), [])

        self.assertEqual(timeout_mock.call_count, 4)
        self.assertEqual(sleep_mock.call_args_list.count(call(2)), 2)

    def test_ninh_binh_city_accepts_new_administrative_alias(self):
        response = [{
            'name': 'Phường Hoa Lư',
            'display_name': 'Phường Hoa Lư, Tỉnh Ninh Bình, Việt Nam',
            'lat': '20.2572484',
            'lon': '105.9718894',
            'category': 'boundary',
            'addresstype': 'administrative',
        }]

        with patch(
            'app.services.geocoding_service.search_location',
            return_value=response
        ):
            coordinates = geocode_city('Ninh Bình')

        self.assertEqual(
            coordinates,
            (20.2572484, 105.9718894)
        )

    def test_city_center_prefers_place_city_over_historic_boundary(self):
        response = [
            {
                'name': 'Thành phố Đà Lạt',
                'display_name': 'Thành phố Đà Lạt, Lâm Đồng',
                'lat': '11.9082632',
                'lon': '108.4572089',
                'category': 'boundary',
                'addresstype': 'historic',
            },
            {
                'name': 'Đà Lạt',
                'display_name': 'Đà Lạt, Lâm Đồng',
                'lat': '11.9402416',
                'lon': '108.4375758',
                'category': 'place',
                'addresstype': 'city',
            },
        ]

        with patch(
            'app.services.geocoding_service.search_location',
            return_value=response
        ):
            coordinates = geocode_city('Đà Lạt')

        self.assertEqual(
            coordinates,
            (11.9402416, 108.4375758)
        )

    def test_geocoding_uses_address_region_and_reports_source(self):
        result = {
            'name': 'Chùa Linh Phước',
            'display_name': (
                'Chùa Linh Phước, Xuân Trường, Đà Lạt, Lâm Đồng, Việt Nam'
            ),
            'lat': '11.9442799',
            'lon': '108.4993994',
            'type': 'place_of_worship',
            'address': {
                'suburb': 'Xuân Trường',
                'city': 'Đà Lạt',
                'state': 'Lâm Đồng',
                'country': 'Việt Nam',
            },
        }

        with patch(
            'app.services.geocoding_service.'
            'search_verified_locations',
            return_value=[]
        ), patch(
            'app.services.geocoding_service.geocode_city',
            return_value=(11.9402416, 108.4375758)
        ), patch(
            'app.services.geocoding_service.search_location',
            return_value=[result]
        ) as search_mock:
            geocoded = geocode_location_with_source(
                'Chùa Linh Phước',
                'Đà Lạt',
                address='Xuân Trường',
                region='Lâm Đồng',
                category='sightseeing',
            )

        self.assertEqual(
            geocoded['coordinates'],
            (11.9442799, 108.4993994)
        )
        self.assertEqual(
            geocoded['source'],
            'OpenStreetMap - Nominatim'
        )
        self.assertIn(
            'Xuân Trường',
            search_mock.call_args[0][0]
        )
        self.assertIn(
            'Lâm Đồng',
            search_mock.call_args[0][0]
        )

    def test_transit_role_uses_region_instead_of_destination_radius(self):
        result = {
            'name': 'Sân bay Cần Thơ',
            'display_name': 'Sân bay Cần Thơ, Cần Thơ, Việt Nam',
            'lat': '10.0853960',
            'lon': '105.7124880',
            'type': 'aerodrome',
            'address': {'city': 'Cần Thơ'},
        }

        with patch(
            'app.services.geocoding_service.search_verified_locations',
            return_value=[],
        ), patch(
            'app.services.geocoding_service.geocode_city',
            return_value=(10.0362046, 105.7872656)
        ), patch(
            'app.services.geocoding_service.search_location',
            return_value=[result]
        ) as search_mock:
            geocoded = geocode_location_with_source(
                'Sân bay Cần Thơ',
                'Đà Lạt',
                departure='Trà Vinh',
                region='Cần Thơ',
                category='transport',
                role='transit',
            )

        self.assertEqual(
            geocoded['coordinates'],
            (10.0853960, 105.7124880)
        )
        query = search_mock.call_args[0][0]
        self.assertIn('Cần Thơ', query)
        self.assertNotIn('Đà Lạt', query)

    def test_osrm_success_is_cached_and_timeout_is_not_cached(self):
        success_response = unittest.mock.Mock()
        success_response.raise_for_status.return_value = None
        success_response.json.return_value = {
            'code': 'Ok',
            'routes': [{
                'distance': 100000,
                'duration': 7200,
            }],
        }

        activities = [
            {'lat': 20.25, 'lng': 105.97},
            {'lat': 21.03, 'lng': 105.85},
        ]
        with patch(
            'app.services.maps_service.requests.get',
            return_value=success_response
        ) as request_mock:
            first = route_summary(activities, 'driving')
            second = route_summary(activities, 'driving')

        self.assertEqual(first, second)
        request_mock.assert_called_once()

        timeout_activities = [
            {'lat': 9.18, 'lng': 105.15},
            {'lat': 10.25, 'lng': 105.97},
        ]
        with patch(
            'app.services.maps_service.requests.get',
            side_effect=requests.Timeout
        ) as timeout_mock:
            self.assertIsNone(
                route_summary(timeout_activities, 'driving')
            )
            self.assertIsNone(
                route_summary(timeout_activities, 'driving')
            )

        self.assertEqual(timeout_mock.call_count, 2)


class DestinationPriceTests(OfflineTestCase):
    def test_destination_aliases_and_accommodation_room_math(self):
        self.assertEqual(destination_from_text(
            'Tham quan Tràng An, Ninh Bình'
        ), 'Ninh Bình')
        self.assertEqual(destination_from_text('TPHCM'), 'TP. Hồ Chí Minh')

        quote = get_accommodation_price('Ninh Binh', 'standard')
        self.assertEqual(quote['amount'], 1000000)
        self.assertEqual(quote['unit'], 'phòng/đêm')
        self.assertEqual(quote['verification_status'], 'unverified_estimate')
        self.assertIsNone(quote['verified_on'])

        estimate = estimate_hotel_cost(
            6,
            2,
            'standard',
            destination='Ninh Bình'
        )
        self.assertEqual(estimate, 6000000)

    def test_catalogue_marks_defaults_and_unmatched_prices_explicitly(self):
        prices = get_destination_prices('Một địa phương chưa có dữ liệu')
        self.assertTrue(prices['uses_general_default'])
        self.assertIn('khung giá tham khảo chung', prices['warning'])

        attraction = get_attraction_price_for_activity(
            'Ninh Bình',
            'Tràng An, Ninh Bình',
            'Đi thuyền tham quan',
            'standard'
        )
        self.assertEqual(attraction['amount'], 250000)
        self.assertEqual(
            attraction['verification_status'],
            'unverified_estimate'
        )
        self.assertIsNone(attraction['verified_on'])
        self.assertIsNone(get_attraction_price_for_activity(
            'Ninh Bình',
            'Một địa điểm khác',
            'Đi thuyền tham quan',
            'standard'
        ))

    def test_invalid_catalogue_reports_general_estimate_fallback(self):
        from app.services.destination_price_service import (
            DestinationPriceDataError,
        )

        with patch(
            'app.services.destination_price_service.load_destination_price_data',
            side_effect=DestinationPriceDataError('invalid test catalogue')
        ):
            prices = get_destination_prices('Ninh Bình')

        self.assertTrue(prices['uses_general_default'])
        self.assertIn('invalid test catalogue', prices['warning'])


class FinalizeBudgetTests(OfflineTestCase):
    def setUp(self):
        super().setUp()
        self.enterContext(patch.multiple(
            'app.services.ai_service',
            geocode_location=Mock(return_value=(None, None)),
            geocode_location_with_source=Mock(return_value={
                'coordinates': (None, None),
                'source': None,
            }),
            find_verified_location_by_id=Mock(return_value=None),
            suggest_verified_alternative=Mock(return_value=None),
            route_summary=Mock(return_value=None),
            find_nearby_restaurants=Mock(return_value=[]),
            get_location_catalog=Mock(return_value=[]),
            geocode_city=Mock(return_value=(None, None)),
            find_verified_location=Mock(return_value=(None, None)),
        ))

    @staticmethod
    def trip(days=1, budget=2000000, people=2, transport='walking'):
        return SimpleNamespace(
            departure='Hà Nội',
            destination='Ninh Bình',
            days=days,
            budget=budget,
            people=people,
            transport=transport
        )

    @staticmethod
    def meal_activities(day=1):
        return [
            {
                'time': '07:30',
                'location': 'Quán ăn',
                'activity': 'Ăn sáng',
                'estimated_cost': 120000,
                'category': 'food'
            },
            {
                'time': '12:00',
                'location': 'Quán ăn',
                'activity': 'Ăn trưa',
                'estimated_cost': 300000,
                'category': 'food'
            },
            {
                'time': '18:00',
                'location': 'Quán ăn',
                'activity': 'Ăn tối',
                'estimated_cost': 400000,
                'category': 'food'
            }
        ]

    def run_finalize(self, data, trip=None):
        warnings = []
        return finalize(data, trip or self.trip(), warnings), warnings

    def test_five_category_breakdown_matches_subtotal_and_reserve_once(self):
        activities = self.meal_activities()
        activities.extend([
            {
                'time': '09:00',
                'location': 'Hồ địa phương',
                'activity': 'Tham quan',
                'estimated_cost': 200000,
                'category': 'sightseeing'
            },
            {
                'time': '20:00',
                'location': 'Cửa hàng',
                'activity': 'Mua quà',
                'estimated_cost': 100000,
                'category': 'other'
            }
        ])
        itinerary, _ = self.run_finalize(
            {'days': [{'activities': activities}]}
        )
        summary = itinerary['budget_summary']

        self.assertEqual(set(summary['breakdown']), {
            'transport', 'accommodation', 'food', 'sightseeing', 'other'
        })
        self.assertEqual(sum(summary['breakdown'].values()), summary['subtotal'])
        self.assertEqual(itinerary['total_estimated_cost'], summary['subtotal'])
        self.assertEqual(summary['reserve_amount'], calculate_reserve(
            summary['subtotal'], summary['budget_level']
        ))
        self.assertEqual(
            summary['estimated_total'],
            summary['subtotal'] + summary['reserve_amount']
        )
        self.assertTrue(summary['is_complete'])

    def test_free_or_included_meal_is_not_charged_again(self):
        meals = self.meal_activities()
        meals[0]['activity'] = 'Ăn sáng miễn phí đã bao gồm trong khách sạn'
        meals[0]['estimated_cost'] = 250000
        itinerary, _ = self.run_finalize(
            {'days': [{'activities': meals}]}
        )
        self.assertEqual(itinerary['budget_summary']['breakdown']['food'], 700000)

    def test_unknown_cost_is_not_converted_to_zero_or_within_budget(self):
        activities = self.meal_activities()
        activities.append({
            'time': '14:00',
            'location': 'Bảo tàng địa phương',
            'activity': 'Tham quan',
            'estimated_cost': None,
            'category': 'sightseeing'
        })
        itinerary, _ = self.run_finalize(
            {'days': [{'activities': activities}]}
        )
        summary = itinerary['budget_summary']

        self.assertIsNone(
            next(
                activity['estimated_cost']
                for activity in itinerary['days'][0]['activities']
                if activity['category'] == 'sightseeing'
            )
        )
        self.assertEqual(summary['unknown_cost_count'], 1)
        self.assertFalse(summary['is_complete'])
        self.assertIsNone(summary['within_budget'])

    def test_known_over_budget_still_warns_when_another_cost_is_unknown(self):
        activities = self.meal_activities()
        activities[1]['estimated_cost'] = 2000000
        activities.append({
            'time': '14:00',
            'location': 'Bảo tàng địa phương',
            'activity': 'Tham quan',
            'estimated_cost': None,
            'category': 'sightseeing'
        })
        itinerary, _ = self.run_finalize(
            {'days': [{'activities': activities}]},
            self.trip(budget=500000)
        )
        summary = itinerary['budget_summary']
        self.assertIsNone(summary['within_budget'])
        self.assertGreater(summary['exceeded'], 0)

    def test_missing_meals_and_required_overnight_stay_mark_estimate_incomplete(self):
        itinerary, warnings = self.run_finalize(
            {'days': [
                {'activities': []},
                {'activities': []}
            ]},
            self.trip(days=2)
        )
        summary = itinerary['budget_summary']
        self.assertFalse(summary['is_complete'])
        self.assertEqual(summary['unknown_cost_count'], 0)
        self.assertGreaterEqual(len(warnings), 4)

    def test_missing_meal_without_catalogue_keeps_budget_incomplete(self):
        plan, warnings = self.run_finalize({"days": [{"activities": self.meal_activities()[:1]}]})
        self.assertFalse(plan["budget_summary"]["is_complete"])
        self.assertTrue(any("bữa tối" in w.lower() and "ăn uống" in w.lower() for w in warnings))

    def test_duplicate_hotel_transition_costs_are_not_counted_repeatedly(self):
        first_day = self.meal_activities()
        first_day.extend([
            {
                'time': '15:00',
                'location': 'Khách sạn Ninh Bình',
                'activity': 'Nhận phòng',
                'estimated_cost': 850000,
                'category': 'accommodation'
            },
            {
                'time': '16:00',
                'location': 'Khách sạn Ninh Bình',
                'activity': 'Nghỉ ngơi tại khách sạn',
                'estimated_cost': 850000,
                'category': 'accommodation'
            }
        ])
        second_day = self.meal_activities()
        second_day.append({
            'time': '08:00',
            'location': 'Khách sạn Ninh Bình',
            'activity': 'Trả phòng',
            'estimated_cost': 850000,
            'category': 'accommodation'
        })
        itinerary, warnings = self.run_finalize(
            {'days': [
                {'activities': first_day},
                {'activities': second_day}
            ]},
            self.trip(days=2, budget=5000000)
        )
        self.assertEqual(
            itinerary['budget_summary']['breakdown']['accommodation'],
            1000000
        )
        self.assertTrue(any('tránh tính trùng' in warning for warning in warnings))

    def test_accommodation_estimate_uses_local_rate_rooms_and_nights(self):
        itinerary, _ = self.run_finalize({
            'days': [
                {'activities': [{
                    'time': '15:00',
                    'location': 'Khách sạn Ninh Bình',
                    'activity': 'Nhận phòng',
                    'estimated_cost': None,
                    'category': 'accommodation'
                }]},
                {'activities': []},
                {'activities': [{
                    'time': '08:00',
                    'location': 'Khách sạn Ninh Bình',
                    'activity': 'Trả phòng',
                    'estimated_cost': None,
                    'category': 'accommodation'
                }]}
            ]
        }, self.trip(days=3))

        hotel = next(
            activity
            for day in itinerary['days']
            for activity in day['activities']
            if activity['category'] == 'accommodation'
            and activity['estimated_cost'] not in (0, None)
        )
        self.assertEqual(hotel['estimated_cost'], 1200000)
        self.assertEqual(hotel['cost_details']['rooms'], 1)
        self.assertEqual(hotel['cost_details']['nights'], 2)
        self.assertEqual(hotel['cost_details']['unit_price'], 600000)

    def test_accommodation_scale_for_four_people_and_gemini_low_quote(self):
        itinerary, warnings = self.run_finalize({
            'days': [
                {'activities': [{
                    'location': 'Khách sạn Ninh Bình',
                    'activity': 'Nhận phòng',
                    'estimated_cost': 600000,
                    'category': 'accommodation'
                }]},
                {'activities': []},
                {'activities': [{
                    'location': 'Khách sạn Ninh Bình',
                    'activity': 'Trả phòng',
                    'estimated_cost': 600000,
                    'category': 'accommodation'
                }]}
            ]
        }, self.trip(days=3, budget=3000000, people=4))

        hotel = next(
            activity
            for day in itinerary['days']
            for activity in day['activities']
            if activity['category'] == 'accommodation'
            and activity['estimated_cost'] not in (0, None)
        )
        self.assertEqual(hotel['estimated_cost'], 2400000)
        self.assertEqual(hotel['cost_details']['rooms'], 2)
        self.assertEqual(hotel['cost_details']['nights'], 2)
        self.assertIn('giá Gemini', ' '.join(warnings))

    def test_accommodation_scale_for_three_people_uses_two_rooms(self):
        itinerary, _ = self.run_finalize({
            'days': [
                {'activities': [{
                    'location': 'Khách sạn Ninh Bình',
                    'activity': 'Nhận phòng',
                    'estimated_cost': None,
                    'category': 'accommodation'
                }]},
                {'activities': []},
                {'activities': [{
                    'location': 'Khách sạn Ninh Bình',
                    'activity': 'Trả phòng',
                    'estimated_cost': None,
                    'category': 'accommodation'
                }]}
            ]
        }, self.trip(days=3, budget=3000000, people=3))

        hotel = next(
            activity
            for day in itinerary['days']
            for activity in day['activities']
            if activity['category'] == 'accommodation'
            and activity['estimated_cost'] not in (0, None)
        )
        self.assertEqual(hotel['estimated_cost'], 2400000)
        self.assertEqual(hotel['cost_details']['rooms'], 2)
        self.assertEqual(hotel['cost_details']['nights'], 2)

    def test_day_trip_and_multiple_hotels_accommodation_totals(self):
        day_trip, _ = self.run_finalize({
            'days': [{'activities': [{
                'location': 'Khách sạn Ninh Bình',
                'activity': 'Nghỉ ngơi',
                'estimated_cost': 600000,
                'category': 'accommodation'
            }]}]
        }, self.trip(days=1, budget=2000000))
        self.assertEqual(
            day_trip['budget_summary']['breakdown']['accommodation'],
            0
        )

        multiple, _ = self.run_finalize({
            'days': [
                {'activities': [{
                    'location': 'Khách sạn A',
                    'activity': 'Nhận phòng',
                    'estimated_cost': None,
                    'category': 'accommodation'
                }]},
                {'activities': [{
                    'location': 'Khách sạn A',
                    'activity': 'Trả phòng',
                    'estimated_cost': None,
                    'category': 'accommodation'
                }, {
                    'location': 'Khách sạn B',
                    'activity': 'Nhận phòng',
                    'estimated_cost': None,
                    'category': 'accommodation'
                }]},
                {'activities': [{
                    'location': 'Khách sạn B',
                    'activity': 'Trả phòng',
                    'estimated_cost': None,
                    'category': 'accommodation'
                }]}
            ]
        }, self.trip(days=3, budget=5000000))
        self.assertEqual(
            multiple['budget_summary']['breakdown']['accommodation'],
            1200000
        )

    def test_fixed_budget_fixture_with_corrected_accommodation(self):
        itinerary, _ = self.run_finalize({
            'days': [{
                'activities': [
                    {
                        'location': 'Hà Nội - Ninh Bình',
                        'activity': 'Di chuyển bằng ô tô',
                        'estimated_cost': 500000,
                        'category': 'transport'
                    },
                    {
                        'location': 'Khách sạn Ninh Bình',
                        'activity': 'Nhận phòng',
                        'estimated_cost': 600000,
                        'category': 'accommodation'
                    },
                    {
                        'location': 'Quán ăn',
                        'activity': 'Ăn uống',
                        'estimated_cost': 1260000,
                        'category': 'food'
                    },
                    {
                        'location': 'Tràng An',
                        'activity': 'Tham quan',
                        'estimated_cost': 1100000,
                        'category': 'sightseeing'
                    }
                ]
            }, {'activities': []}, {'activities': [{
                'location': 'Khách sạn Ninh Bình',
                'activity': 'Trả phòng',
                'estimated_cost': 600000,
                'category': 'accommodation'
            }]}]
        }, self.trip(days=3, budget=3000000, people=2, transport='driving'))

        summary = itinerary['budget_summary']
        self.assertEqual(summary['breakdown']['transport'], 500000)
        self.assertEqual(summary['breakdown']['accommodation'], 1200000)
        self.assertEqual(summary['breakdown']['food'], 1260000)
        self.assertEqual(summary['breakdown']['sightseeing'], 1100000)
        self.assertEqual(summary['subtotal'], 4060000)
        self.assertEqual(summary['reserve_amount'], 406000)
        self.assertEqual(summary['estimated_total'], 4466000)
        self.assertEqual(summary['exceeded'], 1466000)

        stored = json.loads(
            SaveInput(itinerary=itinerary).model_dump_json()
        )['itinerary']
        self.assertEqual(
            stored['budget_summary']['breakdown']['accommodation'],
            1200000
        )
        self.assertEqual(
            stored['budget_summary']['subtotal'],
            4060000
        )

    def test_included_hotel_breakfast_does_not_zero_room_cost_or_add_meal_cost(self):
        first_day = [
            {
                'time': '15:00',
                'location': 'Khách sạn Ninh Bình',
                'activity': 'Nhận phòng, khách sạn đã bao gồm bữa sáng',
                'estimated_cost': 850000,
                'category': 'accommodation'
            },
            {
                'time': '12:00',
                'location': 'Quán ăn',
                'activity': 'Ăn trưa',
                'estimated_cost': 300000,
                'category': 'food'
            },
            {
                'time': '18:00',
                'location': 'Quán ăn',
                'activity': 'Ăn tối',
                'estimated_cost': 400000,
                'category': 'food'
            }
        ]
        second_day = [
            {
                'time': '12:00',
                'location': 'Quán ăn',
                'activity': 'Ăn trưa',
                'estimated_cost': 300000,
                'category': 'food'
            },
            {
                'time': '18:00',
                'location': 'Quán ăn',
                'activity': 'Ăn tối',
                'estimated_cost': 400000,
                'category': 'food'
            }
        ]
        itinerary, _ = self.run_finalize(
            {'days': [
                {'activities': first_day},
                {'activities': second_day}
            ]},
            self.trip(days=2, budget=5000000)
        )
        summary = itinerary['budget_summary']
        self.assertEqual(summary['breakdown']['accommodation'], 1000000)
        self.assertEqual(summary['breakdown']['food'], 1400000)
        self.assertTrue(summary['is_complete'])

    def test_duplicate_paid_sightseeing_activity_is_charged_once(self):
        activities = self.meal_activities()
        duplicate = {
            'time': '14:00',
            'location': 'Tràng An, Ninh Bình',
            'activity': 'Đi thuyền tham quan',
            'estimated_cost': 500000,
            'category': 'sightseeing'
        }
        activities.extend([duplicate.copy(), duplicate.copy()])
        itinerary, _ = self.run_finalize(
            {'days': [{'activities': activities}]}
        )
        summary = itinerary['budget_summary']
        self.assertEqual(summary['breakdown']['sightseeing'], 500000)
        self.assertEqual(summary['unknown_cost_count'], 0)

    def test_sightseeing_uses_reference_floor_but_preserves_higher_gemini_cost(self):
        for gemini_cost, expected_cost in (
            (100000, 300000),
            (450000, 450000)
        ):
            with self.subTest(gemini_cost=gemini_cost):
                activities = self.meal_activities()
                activities.append({
                    'time': '14:00',
                    'location': 'Tràng An, Ninh Bình',
                    'activity': 'Đi thuyền tham quan',
                    'estimated_cost': gemini_cost,
                    'category': 'sightseeing'
                })
                itinerary, _ = self.run_finalize({
                    'days': [{'activities': activities}]
                }, self.trip(budget=1000000))
                sightseeing = next(
                    activity
                    for activity in itinerary['days'][0]['activities']
                    if activity['category'] == 'sightseeing'
                )
                self.assertEqual(
                    sightseeing['estimated_cost'],
                    expected_cost
                )

    def test_osrm_driving_reference_is_applied_once_and_does_not_replace_gemini(self):
        data = {
            'days': [{
                'activities': [{
                    'time': '08:00',
                    'location': 'Hà Nội - Ninh Bình',
                    'activity': 'Di chuyển khứ hồi bằng ô tô',
                    'estimated_cost': None,
                    'category': 'transport'
                }]
            }]
        }
        trip = self.trip(days=1, budget=10000000, transport='driving')
        with (
            patch(
                'app.services.ai_service.geocode_location',
                return_value=(20.0, 105.0)
            ),
            patch(
                'app.services.ai_service.route_summary',
                return_value={
                    'distance_km': 100,
                    'duration_minutes': 120
                }
            )
        ):
            itinerary, _ = self.run_finalize(data, trip)

        transport = next(
            activity
            for activity in itinerary['days'][0]['activities']
            if activity['category'] == 'transport'
        )
        self.assertEqual(transport['estimated_cost'], 620000)
        self.assertEqual(
            itinerary['budget_summary']['breakdown']['transport'],
            620000
        )
        self.assertEqual(
            transport['cost_details']['verification_status'],
            'unverified_estimate'
        )

        data['days'][0]['activities'][0]['estimated_cost'] = 250000
        with (
            patch(
                'app.services.ai_service.geocode_location',
                return_value=(20.0, 105.0)
            ),
            patch(
                'app.services.ai_service.route_summary',
                return_value={
                    'distance_km': 100,
                    'duration_minutes': 120
                }
            )
        ):
            itinerary, _ = self.run_finalize(data, trip)
        transport = next(
            activity
            for activity in itinerary['days'][0]['activities']
            if activity['category'] == 'transport'
        )
        self.assertEqual(transport['estimated_cost'], 620000)

    def test_one_way_taxi_calculation_uses_vehicle_count(self):
        data = {'days': [{'activities': [{
            'location': 'Hà Nội - Ninh Bình',
            'activity': 'Di chuyển một chiều bằng taxi',
            'estimated_cost': 900000,
            'category': 'transport'
        }]}]}
        trip = self.trip(days=1, budget=5000000, people=5, transport='taxi')
        with (
            patch(
                'app.services.ai_service.geocode_location',
                return_value=(20.0, 105.0)
            ),
            patch(
                'app.services.ai_service.route_summary',
                return_value={'distance_km': 100, 'duration_minutes': 120}
            )
        ):
            itinerary, warnings = self.run_finalize(data, trip)

        transport = itinerary['days'][0]['activities'][0]
        self.assertEqual(transport['estimated_cost'], 3000000)
        self.assertEqual(transport['cost_details']['vehicle_count'], 2)
        self.assertEqual(transport['cost_details']['leg_kind'], 'one_way')
        self.assertFalse(any('chiều về' in warning for warning in warnings))

    def test_bus_fallback_from_valid_coordinates_when_osrm_times_out(self):
        data = {'days': [{'activities': [{
            'location': 'Cần Thơ - Vĩnh Long',
            'activity': 'Di chuyển bằng xe khách',
            'estimated_cost': None,
            'category': 'transport'
        }]}]}
        trip = self.trip(days=1, budget=500000, people=2, transport='bus')
        with (
            patch(
                'app.services.ai_service.geocode_location',
                side_effect=lambda location, *args: (
                    (10.03, 105.78)
                    if 'Cần Thơ' in str(location)
                    else (10.25, 105.97)
                )
            ),
            patch(
                'app.services.ai_service.route_summary',
                return_value=None
            )
        ):
            itinerary, _ = self.run_finalize(data, trip)

        transport = itinerary['days'][0]['activities'][0]
        self.assertGreater(transport['estimated_cost'], 0)
        self.assertIn(
            'tọa độ',
            transport['cost_details']['note']
        )
        self.assertEqual(
            transport['cost_details']['distance_basis'],
            'Dự toán từ tọa độ đường thẳng'
        )

    def test_missing_coordinates_keep_gemini_as_unverified_not_zero(self):
        data = {'days': [{'activities': [{
            'location': 'Điểm chưa rõ',
            'activity': 'Di chuyển bằng xe khách',
            'estimated_cost': 500000,
            'category': 'transport'
        }]}]}
        trip = self.trip(days=1, budget=1000000, people=2, transport='bus')
        itinerary, warnings = self.run_finalize(data, trip)

        transport = itinerary['days'][0]['activities'][0]
        self.assertEqual(transport['estimated_cost'], 500000)
        self.assertEqual(
            transport['cost_details']['source'],
            'Gemini estimate'
        )
        self.assertTrue(any(
            'không đủ tọa độ' in warning.casefold()
            for warning in warnings
        ))

    def test_duplicate_transport_activity_is_charged_once(self):
        data = {'days': [{'activities': [
            {
                'location': 'Hà Nội - Ninh Bình',
                'activity': 'Di chuyển khứ hồi bằng ô tô',
                'estimated_cost': 500000,
                'category': 'transport'
            },
            {
                'location': 'Hà Nội - Ninh Bình',
                'activity': 'Phụ phí di chuyển',
                'estimated_cost': 500000,
                'category': 'transport'
            }
        ]}]}
        trip = self.trip(days=3, budget=5000000, people=4, transport='driving')
        with (
            patch(
                'app.services.ai_service.geocode_location',
                return_value=(20.0, 105.0)
            ),
            patch(
                'app.services.ai_service.route_summary',
                return_value={'distance_km': 100, 'duration_minutes': 120}
            )
        ):
            itinerary, _ = self.run_finalize(data, trip)

        transport_activities = [
            activity
            for activity in itinerary['days'][0]['activities']
            if activity['category'] == 'transport'
        ]
        self.assertEqual(
            sum(
                activity['estimated_cost'] or 0
                for activity in transport_activities
            ),
            1080000
        )
        self.assertEqual(
            itinerary['budget_summary']['breakdown']['transport'],
            1080000
        )

    def test_missing_transport_return_leg_is_reported(self):
        activities = self.meal_activities()
        activities.append({
            'time': '08:00',
            'location': 'Hà Nội - Ninh Bình',
            'activity': 'Di chuyển bằng ô tô đến Ninh Bình',
            'estimated_cost': 500000,
            'category': 'transport'
        })
        itinerary, warnings = self.run_finalize(
            {'days': [{'activities': activities}]},
            self.trip(transport='driving')
        )
        self.assertFalse(itinerary['budget_summary']['is_complete'])
        self.assertTrue(any('chiều về' in warning for warning in warnings))


class BudgetOptimizationTests(OfflineTestCase):
    def test_partial_cost_data_still_optimizes_known_categories(self):
        itinerary = {
            'destination': 'Ninh Bình',
            'days': [{
                'activities': [
                    {
                        'category': 'accommodation',
                        'location': 'Khách sạn Ninh Bình',
                        'activity': 'Nhận phòng',
                        'estimated_cost': 1600000,
                        'cost_details': {
                            'destination': 'Ninh Bình',
                            'rooms': 1,
                            'room_capacity': 2,
                            'nights': 2,
                        },
                    },
                    {
                        'category': 'accommodation',
                        'location': 'Khách sạn khác',
                        'activity': 'Lưu trú',
                        'estimated_cost': None,
                    },
                    {
                        'category': 'food',
                        'location': 'Quán ăn',
                        'activity': 'Ăn tối',
                        'estimated_cost': 700000,
                    },
                    {
                        'category': 'food',
                        'location': 'Quán ăn khác',
                        'activity': 'Ăn trưa',
                        'estimated_cost': None,
                    },
                    {
                        'category': 'sightseeing',
                        'location': 'Tràng An',
                        'activity': 'Đi thuyền tham quan',
                        'estimated_cost': 900000,
                        'cost_details': {'quantity': 2},
                    },
                    {
                        'category': 'sightseeing',
                        'location': 'Địa điểm chưa rõ giá',
                        'activity': 'Tham quan',
                        'estimated_cost': 310000,
                    },
                ],
            }],
            'budget_summary': {
                'budget_level': 'economy',
                'budget': 3000000,
                'breakdown': {
                    'transport': 790360,
                    'accommodation': 1600000,
                    'food': 1180000,
                    'sightseeing': 1210000,
                    'other': 0,
                },
                'subtotal': 4780360,
                'reserve_amount': 478036,
                'estimated_total': 5258396,
                'unknown_cost_count': 2,
                'is_complete': False,
            },
        }

        result = build_budget_optimization(
            itinerary,
            SimpleNamespace(
                budget=3000000,
                people=2,
                days=3,
                transport='driving',
                destination='Ninh Bình',
            ),
        )

        suggestions = result['suggestions']
        quantified_suggestions = [
            item for item in suggestions
            if item['estimated_savings'] is not None
        ]
        self.assertEqual(
            {item['category'] for item in quantified_suggestions},
            {'accommodation', 'food', 'sightseeing'},
        )
        self.assertEqual(
            [
                item['category'] for item in quantified_suggestions
            ].count('food'),
            1,
        )
        self.assertEqual(result['savings_status'], 'partial')
        self.assertEqual(result['estimated_savings'], 1606000)
        self.assertFalse(result['is_complete'])
        self.assertFalse(result['within_budget'])
        self.assertFalse(result['applied'])
        self.assertEqual(
            itinerary['budget_summary']['breakdown']['accommodation'],
            1600000,
        )

    def test_fixed_budget_optimization_fixture_recalculates_reserve(self):
        itinerary = {
            'destination': 'Ninh Bình',
            'days': [{'activities': []}],
            'budget_summary': {
                'budget_level': 'economy',
                'budget': 3000000,
                'breakdown': {
                    'transport': 790360,
                    'accommodation': 1200000,
                    'food': 1180000,
                    'sightseeing': 920000,
                    'other': 0,
                },
                'subtotal': 4090360,
                'reserve_rate': 0.10,
                'reserve_amount': 409036,
                'estimated_total': 4499396,
                'unknown_cost_count': 0,
                'is_complete': True,
            },
        }

        alternative_subtotal = 790360 + 900000 + 950000 + 600000
        alternative_reserve = round(alternative_subtotal * 0.10)
        alternative_total = alternative_subtotal + alternative_reserve
        result = calculate_optimized_budget(
            itinerary['budget_summary']['breakdown'],
            {
                'transport': 790360,
                'accommodation': 900000,
                'food': 950000,
                'sightseeing': 600000,
                'other': 0,
            },
            'economy',
            3000000,
        )
        self.assertEqual(alternative_subtotal, 3240360)
        self.assertEqual(alternative_reserve, 324036)
        self.assertEqual(alternative_total, 3564396)
        self.assertEqual(
            result['estimated_savings'],
            4499396 - alternative_total
        )
        self.assertEqual(result['proposed_subtotal'], alternative_subtotal)
        self.assertEqual(result['proposed_reserve'], alternative_reserve)
        self.assertEqual(result['proposed_total'], alternative_total)
        self.assertEqual(result['proposed_exceeded'], 564396)
        self.assertAlmostEqual(
            result['savings_percent'],
            935000 / 4499396 * 100,
            places=4,
        )

    def test_no_alternative_keeps_zero_and_unknown_savings_distinct(self):
        incomplete = {
            'days': [{'activities': [{
                'category': 'transport',
                'activity': 'Di chuyển',
                'estimated_cost': None,
            }]}],
            'budget_summary': {
                'budget_level': 'standard',
                'budget': 1000000,
                'breakdown': {
                    'transport': 0,
                    'accommodation': 0,
                    'food': 0,
                    'sightseeing': 0,
                    'other': 0,
                },
                'subtotal': 0,
                'reserve_amount': 0,
                'estimated_total': 0,
                'unknown_cost_count': 1,
                'is_complete': False,
            },
        }
        unknown = build_budget_optimization(
            incomplete,
            SimpleNamespace(
                budget=1000000,
                people=2,
                days=2,
                transport='driving',
                destination='Ninh Bình',
            ),
        )
        self.assertEqual(unknown['savings_status'], 'unknown')

        complete = copy.deepcopy(incomplete)
        complete['days'][0]['activities'][0]['estimated_cost'] = 0
        complete['budget_summary']['unknown_cost_count'] = 0
        complete['budget_summary']['is_complete'] = True
        zero = build_budget_optimization(
            complete,
            SimpleNamespace(
                budget=1000000,
                people=2,
                days=2,
                transport='driving',
                destination='Ninh Bình',
            ),
        )
        self.assertEqual(zero['savings_status'], 'zero')

    def test_complete_driving_route_comparison_can_quantify_transport_savings(self):
        current = estimate_transport_cost_details(
            100,
            2,
            'driving',
            1,
        )['estimated_cost']
        itinerary = {
            'destination': 'Ninh Bình',
            'days': [{
                'activities': [{
                    'category': 'transport',
                    'activity': 'Di chuyển bằng ô tô',
                    'estimated_cost': current,
                    'cost_details': {
                        'mode': 'driving',
                        'distance_km': 100,
                        'days': 1,
                    },
                }],
                'route_comparison': {
                    'excluded_activities': 0,
                    'before': {'distance_km': 100},
                    'after': {'distance_km': 80},
                },
            }],
            'budget_summary': {
                'budget_level': 'economy',
                'budget': 10000000,
                'breakdown': {
                    'transport': current,
                    'accommodation': 0,
                    'food': 0,
                    'sightseeing': 0,
                    'other': 0,
                },
                'subtotal': current,
                'reserve_amount': calculate_reserve(current, 'economy'),
                'estimated_total': current + calculate_reserve(
                    current,
                    'economy',
                ),
                'unknown_cost_count': 0,
                'is_complete': True,
            },
        }

        result = build_budget_optimization(
            itinerary,
            SimpleNamespace(
                budget=10000000,
                people=2,
                days=1,
                transport='driving',
                destination='Ninh Bình',
            ),
        )

        transport_suggestion = next(
            item for item in result['suggestions']
            if item['category'] == 'transport'
            and item['estimated_savings'] is not None
        )
        self.assertEqual(transport_suggestion['current_cost'], current)
        self.assertEqual(
            transport_suggestion['alternative_cost'],
            estimate_transport_cost_details(
                80,
                2,
                'driving',
                1,
            )['estimated_cost'],
        )
        self.assertEqual(
            result['estimated_savings'],
            result['original_total'] - result['proposed_total'],
        )
        self.assertGreater(
            result['estimated_savings'],
            transport_suggestion['estimated_savings'],
        )

    def test_alternative_suggestions_do_not_conflict_or_change_constraints(self):
        itinerary = {
            'destination': 'Ninh Bình',
            'days': [{'activities': [
                {
                    'category': 'accommodation',
                    'location': 'Khách sạn Ninh Bình',
                    'activity': 'Nhận phòng',
                    'estimated_cost': 1200000,
                    'cost_details': {
                        'destination': 'Ninh Bình',
                        'rooms': 2,
                        'room_capacity': 2,
                        'nights': 2,
                    },
                },
                {
                    'category': 'transport',
                    'activity': 'Di chuyển bằng ô tô',
                    'estimated_cost': 790360,
                },
            ]}],
            'budget_summary': {
                'budget_level': 'standard',
                'budget': 3000000,
                'breakdown': {
                    'transport': 790360,
                    'accommodation': 1200000,
                    'food': 0,
                    'sightseeing': 0,
                    'other': 0,
                },
                'subtotal': 1990360,
                'reserve_amount': 238843,
                'estimated_total': 2229203,
                'unknown_cost_count': 0,
                'is_complete': True,
            },
        }

        result = build_budget_optimization(
            itinerary,
            SimpleNamespace(
                budget=3000000,
                people=4,
                days=3,
                transport='driving',
                destination='Ninh Bình',
            ),
            [
                {
                    'category': 'accommodation',
                    'description': 'Tìm homestay thay thế',
                    'reason': 'Phù hợp số người',
                },
                {
                    'category': 'transport',
                    'description': 'Gom địa điểm gần nhau',
                    'reason': 'Giữ nguyên phương tiện',
                },
            ],
        )

        accommodation = [
            item for item in result['suggestions']
            if item['category'] == 'accommodation'
        ]
        transport = [
            item for item in result['suggestions']
            if item['category'] == 'transport'
        ]
        self.assertEqual(len(accommodation), 1)
        self.assertTrue(transport)
        self.assertFalse(result['applied'])
    def test_proposed_cost_reserve_savings_and_percent_are_consistent(self):
        itinerary = {
            'destination': 'Ninh Bình',
            'days': [{
                'activities': [{
                    'category': 'accommodation',
                    'location': 'Khách sạn',
                    'activity': 'Nhận phòng',
                    'estimated_cost': 2200000,
                    'cost_details': {
                        'destination': 'Ninh Bình',
                        'rooms': 1,
                        'room_capacity': 2,
                        'nights': 1
                    }
                }]
            }],
            'budget_summary': {
                'budget_level': 'premium',
                'budget': 1200000,
                'breakdown': {
                    'transport': 0,
                    'accommodation': 2200000,
                    'food': 0,
                    'sightseeing': 0,
                    'other': 0
                },
                'subtotal': 2200000,
                'reserve_amount': 330000,
                'estimated_total': 2530000,
                'unknown_cost_count': 0,
                'is_complete': True
            }
        }
        original = copy.deepcopy(itinerary)
        result = build_budget_optimization(
            itinerary,
            SimpleNamespace(
                budget=1200000,
                people=2,
                days=2,
                destination='Ninh Bình'
            )
        )

        self.assertEqual(result['proposed_subtotal'], 1000000)
        self.assertEqual(result['proposed_reserve'], 150000)
        self.assertEqual(result['proposed_total'], 1150000)
        self.assertEqual(
            result['estimated_savings'],
            2530000 - result['proposed_total']
        )
        self.assertAlmostEqual(
            result['savings_percent'],
            result['estimated_savings'] / 2530000 * 100
        )
        self.assertTrue(result['within_budget'])
        self.assertFalse(result['applied'])
        self.assertEqual(itinerary, original)

    def test_no_savings_and_incomplete_budget_are_not_overstated(self):
        itinerary = {
            'days': [{
                'activities': [{
                    'category': 'sightseeing',
                    'location': 'Chưa rõ giá',
                    'activity': 'Tham quan',
                    'estimated_cost': None
                }]
            }],
            'budget_summary': {
                'budget_level': 'standard',
                'budget': 1000000,
                'breakdown': {
                    'transport': 0,
                    'accommodation': 0,
                    'food': 0,
                    'sightseeing': 0,
                    'other': 0
                },
                'subtotal': 0,
                'reserve_amount': 0,
                'estimated_total': 0,
                'unknown_cost_count': 1,
                'is_complete': False
            }
        }
        result = build_budget_optimization(
            itinerary,
            SimpleNamespace(budget=1000000, people=2, days=1)
        )
        self.assertFalse(result['is_complete'])
        self.assertIsNone(result['within_budget'])
        self.assertEqual(result['estimated_savings'], 0)
        self.assertEqual(result['proposed_total'], 0)

    def test_legacy_api_payload_keeps_budget_fields(self):
        trip = TripInput(
            departure='Hà Nội',
            destination='Ninh Bình',
            days=1,
            budget=2000000,
            people=2,
            transport='walking'
        )
        generated = {
            'itinerary': {
                'destination': 'Ninh Bình',
                'days': [{
                    'day': 1,
                    'activities': [
                        {
                            'time': '07:30',
                            'location': 'Quán ăn',
                            'activity': 'Ăn sáng',
                            'estimated_cost': 120000,
                            'category': 'food'
                        },
                        {
                            'time': '12:00',
                            'location': 'Quán ăn',
                            'activity': 'Ăn trưa',
                            'estimated_cost': 300000,
                            'category': 'food'
                        },
                        {
                            'time': '18:00',
                            'location': 'Quán ăn',
                            'activity': 'Ăn tối',
                            'estimated_cost': 400000,
                            'category': 'food'
                        }
                    ]
                }],
                'total_estimated_cost': 820000,
                'budget_summary': {
                    'budget_level': 'standard',
                    'budget': 2000000,
                    'breakdown': {
                        'transport': 0,
                        'accommodation': 0,
                        'food': 820000,
                        'sightseeing': 0,
                        'other': 0
                    },
                    'subtotal': 820000,
                    'reserve_rate': PRICE_RANGES['standard']['reserve'],
                    'reserve_amount': 98400,
                    'estimated_total': 918400,
                    'remaining': 1081600,
                    'exceeded': 0,
                    'within_budget': True,
                    'unknown_cost_count': 0,
                    'is_complete': True
                }
            },
            'mode': 'demo',
            'warnings': []
        }
        with (
            patch('app.main.generate', return_value=generated),
            patch('app.main.compare_routes', return_value=None)
        ):
            response = create_itinerary(trip)

        itinerary = response['itinerary']
        self.assertIn('budget_summary', itinerary)
        self.assertIn('budget_optimization', itinerary)
        payload = SaveInput(itinerary=itinerary).model_dump_json()
        stored = json.loads(payload)['itinerary']
        self.assertIn('budget_summary', stored)
        self.assertIn('budget_optimization', stored)
        self.assertEqual(
            stored['total_estimated_cost'],
            stored['budget_summary']['subtotal']
        )


if __name__ == '__main__':
    unittest.main()
