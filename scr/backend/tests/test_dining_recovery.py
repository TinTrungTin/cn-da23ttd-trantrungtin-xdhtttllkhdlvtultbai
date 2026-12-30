import json
from types import SimpleNamespace
from unittest.mock import patch

import requests

from app.services.ai_service import finalize
from app.services.geocoding_service import (
    DINING_OVERPASS_URLS,
    find_nearby_restaurants,
    get_geocoding_request_stats,
)
from tests.support import OfflineTestCase
from tests.test_itinerary_duplicates import activity, located


def restaurant(identifier, name, *, lat=11.9405, lng=108.4425, **tags):
    return {
        'type': 'node',
        'id': identifier,
        'lat': lat,
        'lon': lng,
        'tags': {'name': name, 'amenity': 'restaurant', **tags},
    }


def overpass(scoped=(), addressed=()):
    response = requests.Response()
    response.status_code = 200
    response._content = json.dumps({
        'elements': [*scoped, {'type': 'count', 'tags': {'total': str(len(scoped))}}, *addressed],
    }).encode('utf-8')
    return response


class DiningRecoveryTests(OfflineTestCase):
    def setUp(self):
        super().setUp()
        self.trip = SimpleNamespace(
            departure='Trà Vinh', destination='Đà Lạt', transport='walking',
            people=2, budget=5200000, days=1, preferences=[],
        )
        self.only_restaurant = located('Banh Can Le', 'VL-177', address='44 Yersin')
        self.sight = located('Điểm tham quan mẫu', 'VL-66', category='sightseeing', lat=11.941)
        records = {item['location_id']: item for item in (self.only_restaurant, self.sight)}
        self.enterContext(patch(
            'app.services.ai_service.find_verified_location_by_id',
            side_effect=lambda location_id, *_: records.get(location_id),
        ))
        self.catalogue = self.enterContext(patch(
            'app.services.ai_service.get_location_catalog', return_value=[self.only_restaurant],
        ))
        self.local_center = self.enterContext(patch(
            'app.services.ai_service.find_verified_location', return_value=(None, None),
        ))
        self.city_center = self.enterContext(patch(
            'app.services.ai_service.geocode_city', return_value=(None, None),
        ))
        self.geocode = self.enterContext(patch(
            'app.services.ai_service.geocode_location_with_source',
            return_value={'coordinates': (None, None), 'source': None},
        ))
        self.enterContext(patch('app.services.geocoding_service.time.sleep'))

    def sight_at(self, time='09:00'):
        return activity(time, self.sight['name'], 'Tham quan', 'sightseeing', location_id='VL-66')

    def set_meal(self, time, description, verified=False):
        return activity(
            time, 'Banh Can Le' if verified else 'Chưa xác định địa điểm', description,
            location_id='VL-177' if verified else None,
        )

    def meals(self, *days):
        self.trip.days = len(days)
        warnings = []
        result = finalize({'days': [{'activities': day} for day in days]}, self.trip, warnings)
        return [
            stop for day in result['days'] for stop in day['activities'] if stop['category'] == 'food'
        ], warnings

    def test_seven_restaurants_are_assigned_across_three_days_with_one_query(self):
        restaurants = [restaurant(index, f'Quán mẫu {index}') for index in range(1, 6)]
        restaurants.append(restaurant(6, 'Quán bánh mì mẫu', breakfast='yes'))
        with patch('app.services.geocoding_service.requests.post', return_value=overpass(restaurants)) as post:
            meals, warnings = self.meals(
                [self.sight_at(), self.set_meal('12:30', 'Ăn trưa'), self.set_meal('18:30', 'Ăn tối')],
                [
                    self.set_meal('07:30', 'Ăn sáng', verified=True), self.sight_at('10:00'),
                    self.set_meal('13:30', 'Ăn trưa bánh canh', verified=True),
                    self.set_meal('18:30', 'Ăn tối'),
                ],
                [self.set_meal('07:30', 'Ăn sáng'), self.set_meal('13:00', 'Ăn trưa')],
            )

        self.assertEqual(len(meals), 7)
        self.assertEqual(len({meal['location'] for meal in meals}), 7)
        self.assertTrue(all(meal['coordinate_source'] for meal in meals))
        self.assertEqual(sum(meal['location_id'] == 'VL-177' for meal in meals), 1)
        self.assertEqual(meals[3]['activity'], 'Ăn trưa')
        self.assertTrue(any('Cần xác nhận giờ mở cửa' in warning for warning in warnings))
        self.assertEqual(get_geocoding_request_stats()['overpass'], 1)
        post.assert_called_once()
        self.geocode.assert_not_called()

    def test_empty_local_catalogue_uses_city_as_search_anchor_only(self):
        self.trip.destination = 'Cần Thơ'
        self.catalogue.return_value = []
        self.city_center.return_value = (10.04, 105.78)
        node = restaurant(21, 'Quán mẫu miền Tây', lat=10.041, lng=105.783)
        with patch('app.services.geocoding_service.requests.post', return_value=overpass([node])) as post:
            meals, _ = self.meals([self.set_meal('12:00', 'Ăn trưa')])

        self.assertEqual(meals[0]['location'], node['tags']['name'])
        self.assertEqual((meals[0]['lat'], meals[0]['lng']), (10.041, 105.783))
        self.assertIsNone(meals[0]['address'])
        self.city_center.assert_called_once_with('Cần Thơ')
        self.assertIn('around:1300,10.04,105.78', post.call_args.kwargs['data']['data'])

    def test_address_conflict_and_missing_boundary_evidence_are_rejected(self):
        self.catalogue.return_value = []
        self.local_center.return_value = (11.940, 108.442)
        wrong = restaurant(21, 'Quán mẫu sai tỉnh', **{'addr:city': 'Nha Trang'})
        ambiguous = restaurant(22, 'Quán mẫu chưa rõ vùng')
        different_city = restaurant(23, 'Quán mẫu sai thành phố', **{
            'addr:city': 'Bảo Lộc', 'addr:ward': 'Xuân Hương - Đà Lạt',
        })
        with patch('app.services.geocoding_service.requests.post', return_value=overpass(
            scoped=[wrong, different_city], addressed=[ambiguous],
        )) as post:
            meals, warnings = self.meals([self.set_meal('12:00', 'Ăn trưa')])
        self.assertEqual(meals[0]['location'], 'Chưa xác định địa điểm')
        self.assertIsNone(meals[0]['lat'])
        self.assertTrue(any('Chưa tìm được quán ăn phù hợp' in warning for warning in warnings))
        self.assertEqual(post.call_count, 2)

    def test_finds_verified_breakfast_and_cafe_by_type_not_just_distance(self):
        self.catalogue.return_value = []
        self.local_center.return_value = (11.940, 108.442)
        candidates = [
            restaurant(1, 'Mẫu quán đóng buổi sáng', opening_hours='17:00-21:00'),
            restaurant(2, 'Mẫu nhà hàng không phục vụ sáng', breakfast='no'),
            restaurant(3, 'Mẫu Bánh mì buổi sáng', lat=11.942, breakfast='yes'),
            restaurant(4, 'Mẫu quán cà phê', amenity='cafe'),
        ]
        with patch('app.services.geocoding_service.requests.post', return_value=overpass(candidates)):
            meals, _ = self.meals([
                self.set_meal('07:30', 'An sang banh canh'),
                self.set_meal('15:30', 'Cà phê và ăn nhẹ'),
            ])
        self.assertEqual([meal['location'] for meal in meals], [
            'Mẫu Bánh mì buổi sáng', 'Mẫu quán cà phê',
        ])
        self.assertEqual(meals[0]['activity'], 'Ăn sáng')
        self.assertEqual(meals[1]['activity'], 'Cà phê và ăn nhẹ')

    def test_second_search_expands_and_is_shared_by_all_remaining_meals(self):
        self.catalogue.return_value = []
        self.local_center.return_value = (11.940, 108.442)
        with patch('app.services.geocoding_service.requests.post', side_effect=[
            overpass(),
            overpass([
                restaurant(21, 'Quán mẫu khu vực rộng 1', lat=11.95),
                restaurant(22, 'Quán mẫu khu vực rộng 2', lat=11.951),
            ]),
        ]) as post:
            meals, _ = self.meals([
                self.set_meal('12:00', 'Ăn trưa'), self.set_meal('18:00', 'Ăn tối'),
            ])
        self.assertEqual(len([meal for meal in meals if meal['coordinate_source']]), 2)
        self.assertEqual(post.call_count, 2)
        self.assertIn('around:1300', post.call_args_list[0].kwargs['data']['data'])
        self.assertIn('around:3200', post.call_args_list[1].kwargs['data']['data'])

    def test_overpass_failure_reuses_verified_venue_across_days_only_as_last_resort(self):
        with patch('app.services.geocoding_service.requests.post', side_effect=requests.Timeout) as post:
            meals, warnings = self.meals(
                [self.set_meal('07:30', 'Ăn sáng')],
                [self.set_meal('07:30', 'Ăn sáng', verified=True), self.set_meal('12:30', 'Ăn trưa')],
                [self.set_meal('07:30', 'Ăn sáng')],
            )

        self.assertEqual(post.call_count, 2)
        self.assertEqual([meal['location_id'] for meal in meals], ['VL-177', 'VL-177', None, 'VL-177'])
        self.assertEqual(sum('dùng lại quán đã xác minh' in w for w in warnings), 2)
        self.assertEqual(meals[2]['location'], 'Chưa xác định địa điểm')

    def test_verified_id_with_a_different_venue_name_drops_ai_menu_claim(self):
        meals, _ = self.meals([
            activity(
                '12:00', 'Quán bánh canh mẫu', 'Ăn trưa bánh canh đặc biệt',
                location_id='VL-177', estimated_cost=950000,
            ),
        ])
        self.assertEqual(meals[0]['location'], 'Banh Can Le')
        self.assertEqual(meals[0]['activity'], 'Ăn trưa')
        self.assertNotEqual(meals[0]['estimated_cost'], 950000)

    def test_no_verified_anchor_does_not_assign_fake_coordinates_or_call_overpass(self):
        self.catalogue.return_value = []
        with patch('app.services.geocoding_service.requests.post') as post:
            meals, _ = self.meals([self.set_meal('12:00', 'Ăn trưa')])
        self.assertEqual(meals[0]['location'], 'Chưa xác định địa điểm')
        self.assertIsNone(meals[0]['lat'])
        self.assertIsNone(meals[0]['lng'])
        post.assert_not_called()

    def test_nominatim_named_lookup_budget_does_not_query_generic_meals(self):
        self.catalogue.return_value = []
        meals, _ = self.meals([
            self.set_meal('07:00', 'Ăn sáng'),
            *[
                activity(f'{hour:02d}:00', f'Tên quán do AI gợi ý {hour}', 'Ăn nhẹ')
                for hour in range(9, 17, 2)
            ],
        ])
        self.assertEqual(self.geocode.call_count, 3)
        self.assertTrue(all(meal['location'] == 'Chưa xác định địa điểm' for meal in meals))
        self.assertTrue(all(meal['lat'] is None for meal in meals))

    def test_preferred_sights_before_and_after_beat_candidates_near_old_venue(self):
        self.only_restaurant.update(located('Quán cũ', 'VL-177', lat=11.92))
        near_old = restaurant(23, 'Quán mẫu gần nơi cũ', lat=11.9205)
        near_route = restaurant(24, 'Quán mẫu ngay tuyến tham quan', lat=11.9405)
        with patch('app.services.geocoding_service.requests.post', return_value=overpass([near_old, near_route])):
            meals, _ = self.meals([
                self.set_meal('07:00', 'Ăn sáng', verified=True),
                self.sight_at('09:00'),
                self.set_meal('12:00', 'Ăn trưa'),
            ])
        self.assertEqual(meals[1]['location'], near_route['tags']['name'])


class DiningOverpassTests(OfflineTestCase):
    def setUp(self):
        super().setUp()
        self.enterContext(patch('app.services.geocoding_service.time.sleep'))

    def search(self, radius=1300):
        return find_nearby_restaurants(11.94, 108.442, radius, 'dining', destination='Đà Lạt')

    def test_successful_empty_and_populated_responses_use_scoped_cache(self):
        with patch('app.services.geocoding_service.requests.post', side_effect=[
            overpass(), overpass([restaurant(32, 'Quán mẫu từ cache')]),
        ]) as post:
            self.assertEqual(self.search(), [])
            self.assertEqual(self.search(), [])
            wider = self.search(3200)
            self.assertEqual(self.search(3200), wider)
        self.assertEqual(len(wider), 1)
        self.assertEqual(post.call_count, 2)
        self.assertEqual(get_geocoding_request_stats()['cache_hits'], 2)

    def test_circuit_opens_after_two_failed_queries_per_endpoint(self):
        with patch('app.services.geocoding_service.requests.post', side_effect=requests.Timeout) as post:
            self.assertIsNone(self.search())
            self.assertIsNone(self.search(1800))
            self.assertIsNone(self.search(3200))
        self.assertEqual(post.call_count, 4)

    def test_retry_after_prevents_request_to_rate_limited_endpoint_on_expansion(self):
        limited = requests.Response()
        limited.status_code = 429
        limited.headers['Retry-After'] = '90'
        with patch('app.services.geocoding_service.requests.post', side_effect=[
            limited, overpass(), overpass(),
        ]) as post:
            self.assertEqual(self.search(), [])
            self.assertEqual(self.search(3200), [])
        self.assertEqual(
            [call.args[0] for call in post.call_args_list],
            [DINING_OVERPASS_URLS[0], DINING_OVERPASS_URLS[1], DINING_OVERPASS_URLS[1]],
        )
