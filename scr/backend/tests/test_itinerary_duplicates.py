import copy
import json
from types import SimpleNamespace
from unittest.mock import Mock, patch

import requests

from app.services.ai_service import finalize, generate
from app.services.budget_service import (
    estimate_food_cost,
    estimate_transport_cost_details,
    select_budget_level,
)
from app.services.geocoding_service import geocode_location_with_source
from tests.support import OfflineTestCase


def activity(time, name, description, category='food', **fields):
    return {
        'time': time,
        'location': name,
        'activity': description,
        'category': category,
        'estimated_cost': 180000,
        'duration_minutes': 45,
        **fields,
    }


def located(name, location_id=None, *, lat=11.940, lng=108.442,
            category='food', address=None, destination='Đà Lạt'):
    return {
        'name': name,
        'location_id': location_id,
        'category': category,
        'destination': destination,
        'address': address,
        'latitude': lat,
        'longitude': lng,
        'lat': lat,
        'lng': lng,
        'source': 'OpenStreetMap - Nominatim',
    }


class ItineraryDuplicateTests(OfflineTestCase):
    def setUp(self):
        super().setUp()
        self.trip = SimpleNamespace(
            departure='Trà Vinh', destination='Đà Lạt', transport='walking',
            people=2, budget=5000000, days=1, preferences=[],
        )
        self.lookup = self.enterContext(patch(
            'app.services.ai_service.find_verified_location_by_id', return_value=None,
        ))
        self.geocode = self.enterContext(patch(
            'app.services.ai_service.geocode_location_with_source',
            return_value={'coordinates': (None, None), 'source': None},
        ))
        self.catalog = self.enterContext(patch(
            'app.services.ai_service.get_location_catalog', return_value=[],
        ))
        self.nearby = self.enterContext(patch(
            'app.services.ai_service.find_nearby_restaurants', return_value=[],
        ))
        self.enterContext(patch(
            'app.services.ai_service.suggest_verified_alternative', return_value=None,
        ))
        self.enterContext(patch(
            'app.services.ai_service.geocode_city', return_value=(None, None),
        ))
        self.enterContext(patch(
            'app.services.ai_service.find_verified_location', return_value=(None, None),
        ))

    def finish(self, *days):
        self.trip.days = len(days)
        warnings = []
        itinerary = finalize({'days': [{'activities': day} for day in days]}, self.trip, warnings)
        return itinerary, warnings

    def identified(self, *venues):
        by_id = {venue['location_id']: venue for venue in venues}
        self.lookup.side_effect = lambda location_id, *_: by_id.get(location_id)

    def test_second_day_lunch_at_same_restaurant_uses_verified_replacement(self):
        self.identified(located('Bánh Căn Lệ', 'VL-1'))
        self.catalog.return_value = [
            located('Quán thay thế trong dữ liệu mẫu', 'VL-2', lat=11.942, address='5 Đường Hòa Bình'),
        ]
        lunch = activity('13:30', 'Banh Can Le', 'Ăn trưa tại quán cũ', location_id='VL-1')
        breakfast = activity('07:30', 'Banh Can Le', 'Ăn sáng', location_id='VL-1')
        result, warnings = self.finish(
            [activity('08:00', 'Đà Lạt', 'Đến nơi', 'transport', role='destination')],
            [lunch, breakfast],
        )
        stops = result['days'][1]['activities']
        self.assertEqual([item['time'] for item in stops], ['07:30', '13:30'])
        self.assertEqual([item['location_id'] for item in stops], ['VL-1', 'VL-2'])
        self.assertEqual(stops[1]['address'], '5 Đường Hòa Bình')
        self.assertEqual(stops[1]['coordinate_source'], self.catalog.return_value[0]['source'])
        self.assertEqual(stops[1]['activity'], 'Ăn trưa')
        self.assertTrue(any('Ngày 2' in notice and 'Đã đổi sang' in notice for notice in warnings))
        self.nearby.assert_not_called()

    def test_cross_day_replacement_does_not_take_planned_future_location(self):
        self.trip.destination = 'Cần Thơ'
        original = located('Điểm tham quan A', 'VL-1', category='sightseeing', destination='Cần Thơ')
        future = located('Điểm tham quan B', 'VL-2', category='sightseeing', destination='Cần Thơ')
        unused = located('Điểm tham quan C', 'VL-3', category='sightseeing', destination='Cần Thơ')
        self.identified(original, future)
        self.catalog.return_value = [future, unused]

        def visit(venue):
            return activity('08:00', venue['name'], 'Tham quan', 'sightseeing', location_id=venue['location_id'])

        result, _ = self.finish([visit(original)], [visit(original)], [visit(future)])
        self.assertEqual(
            [day['activities'][0]['location_id'] for day in result['days']],
            ['VL-1', 'VL-3', 'VL-2'],
        )
        self.assertIsNone(result['days'][1]['activities'][0]['estimated_cost'])
        self.catalog.assert_called_once_with('Cần Thơ', category='sightseeing', limit=60)

    def test_accentless_name_with_small_coordinate_difference_is_the_same_stop(self):
        self.geocode.side_effect = [
            {'coordinates': (11.94000, 108.442), 'source': 'OpenStreetMap', 'dining_tags': {'amenity': 'restaurant'}},
            {'coordinates': (11.94015, 108.442), 'source': 'OpenStreetMap', 'dining_tags': {'amenity': 'restaurant'}},
        ]
        result, _ = self.finish([
            activity('07:30', 'Quán Bánh Căn Lệ', 'Ăn sáng'),
            activity('13:30', 'Banh Can Le', 'Ăn trưa'),
        ])
        self.assertEqual(result['days'][0]['activities'][1]['location'], 'Chưa xác định địa điểm')

    def test_different_branches_with_same_name_and_close_coordinates_are_kept(self):
        self.geocode.side_effect = [
            {'coordinates': (11.94000, 108.442), 'source': 'OpenStreetMap',
             'address': address, 'dining_tags': {'amenity': 'cafe'}}
            for address in ('12 Đường A', '16 Đường A')
        ]
        result, _ = self.finish([
            activity('07:30', 'Cà phê A', 'Cà phê', address='12 Đường A'),
            activity('13:30', 'Ca phe A', 'Cà phê', address='16 Đường A'),
        ])
        stops = result['days'][0]['activities']
        self.assertEqual([item['address'] for item in stops], ['12 Đường A', '16 Đường A'])
        self.catalog.assert_not_called()

    def test_hotel_and_transit_stops_can_repeat(self):
        hotel = located('Khách sạn A', 'VL-1', category='accommodation')
        station = located('Bến xe A', 'VL-2', category='transport')
        self.identified(hotel, station)
        check_in = activity('14:00', hotel['name'], 'Nhận phòng', 'accommodation', location_id='VL-1')
        check_out = activity('08:00', hotel['name'], 'Trả phòng', 'accommodation', location_id='VL-1')
        transit = activity('10:00', station['name'], 'Di chuyển', 'transport', location_id='VL-2', role='transit')
        result, _ = self.finish([transit, check_in], [check_out, transit])
        self.assertEqual(
            [[item['location_id'] for item in day['activities']] for day in result['days']],
            [['VL-2', 'VL-1'], ['VL-1', 'VL-2']],
        )
        self.catalog.assert_not_called()

    def test_missing_alternative_keeps_meal_without_old_address_id_or_coordinates(self):
        self.identified(located('Quán ăn A', 'VL-1', address='1 Đường A'))
        result, warnings = self.finish([
            activity('07:30', 'Quán ăn A', 'Ăn sáng', location_id='VL-1'),
            activity('13:30', 'Quán ăn A', 'Ăn trưa', location_id='VL-1', estimated_cost=950000),
        ])
        lunch = result['days'][0]['activities'][1]
        self.assertEqual(lunch['activity'], 'Ăn trưa')
        self.assertEqual(lunch['location'], 'Chưa xác định địa điểm')
        for field in ('address', 'location_id', 'lat', 'lng', 'coordinate_source'):
            self.assertIsNone(lunch[field])
        self.assertNotEqual(lunch['estimated_cost'], 950000)
        self.assertTrue(any('chưa tìm được quán thay thế' in notice for notice in warnings))

    def test_overpass_timeout_uses_meal_placeholder(self):
        from app.services.geocoding_service import find_nearby_restaurants

        self.nearby.side_effect = find_nearby_restaurants
        self.identified(located('Quán ăn A', 'VL-1'))
        with (
            patch('app.services.geocoding_service.requests.post', side_effect=requests.Timeout) as post,
            patch('app.services.geocoding_service.time.sleep'),
        ):
            result, warnings = self.finish([
                activity('07:30', 'Quán ăn A', 'Ăn sáng', location_id='VL-1'),
                activity('13:30', 'Quán ăn A', 'Ăn trưa', location_id='VL-1'),
            ])
        self.assertEqual(post.call_count, 2)
        lunch = result['days'][0]['activities'][1]
        self.assertEqual(lunch['location'], 'Chưa xác định địa điểm')
        self.assertIsNone(lunch['lat'])
        self.assertTrue(any('chưa tìm được quán thay thế' in notice for notice in warnings))

    def test_overpass_candidates_must_fit_area_venue_and_opening_hours(self):
        self.identified(located('Quán ăn A', 'VL-1'))
        candidate = {
            **located('Quán trong dữ liệu bản đồ mẫu'),
            'amenity': 'restaurant',
            'administrative_address': {'city': 'Đà Lạt'},
            'opening_hours': '11:00-16:00',
        }
        self.nearby.return_value = [
            {**candidate, 'name': 'Ngoài khu vực', 'administrative_address': {'city': 'Cần Thơ'}},
            {**candidate, 'name': 'Chỉ bán cà phê', 'amenity': 'cafe'},
            {**candidate, 'name': 'Giờ mở cửa không phù hợp', 'opening_hours': '17:00-20:00'},
            candidate,
        ]
        result, _ = self.finish([
            activity('07:30', 'Quán ăn A', 'Ăn sáng', location_id='VL-1'),
            activity('13:30', 'Quán ăn A', 'Ăn trưa', location_id='VL-1'),
        ])
        self.assertEqual(result['days'][0]['activities'][1]['location'], candidate['name'])
        self.nearby.assert_called_once_with(
            11.940, 108.442, 1300, venue_type='dining', destination='Đà Lạt', anchors=(),
        )

    def test_location_is_not_replaced_when_reference_cost_exceeds_allowance(self):
        self.trip.budget = 100000
        self.identified(located('Quán ăn A', 'VL-1'))
        self.catalog.return_value = [located('Quán mẫu B', 'VL-2')]
        result, _ = self.finish([
            activity('07:30', 'Quán ăn A', 'Ăn sáng', location_id='VL-1'),
            activity('13:30', 'Quán ăn A', 'Ăn trưa', location_id='VL-1', estimated_cost=1000),
        ])
        self.assertEqual(result['days'][0]['activities'][1]['location'], 'Chưa xác định địa điểm')
        self.assertFalse(result['budget_summary']['within_budget'])

    def test_replacement_recalculates_route_travel_and_cost_from_new_place(self):
        self.trip.transport = 'driving'
        self.identified(
            located('Bến xe A', 'VL-9', lat=11.941, lng=108.443, category='transport'),
            located('Quán ăn A', 'VL-1'),
            located('Bảo tàng A', 'VL-3', lat=11.943, lng=108.445, category='sightseeing'),
        )
        self.catalog.return_value = [located('Quán mẫu B', 'VL-2', lat=11.942, lng=108.444)]
        activities = [
            activity('06:00', 'Bến xe A', 'Di chuyển khứ hồi bằng ô tô', 'transport', location_id='VL-9'),
            activity('07:30', 'Quán ăn A', 'Ăn sáng', location_id='VL-1'),
            activity('13:30', 'Quán ăn A', 'Ăn trưa', location_id='VL-1', estimated_cost=800000),
            activity('15:30', 'Bảo tàng A', 'Tham quan', 'sightseeing', location_id='VL-3'),
        ]
        original = copy.deepcopy(activities)

        def osrm(url, **_):
            coordinates = url.split('/')[-1].split(';')
            if len(coordinates) == 4:
                distance, minutes = 12000, 25
            elif coordinates == ['108.442,11.94', '108.444,11.942']:
                distance, minutes = 4000, 6
            elif coordinates == ['108.444,11.942', '108.445,11.943']:
                distance, minutes = 4500, 8
            else:
                distance, minutes = 100000, 120
            response = Mock()
            response.json.return_value = {
                'code': 'Ok',
                'routes': [{'distance': distance, 'duration': minutes * 60}],
            }
            return response

        with (
            patch('app.services.ai_service.geocode_location', side_effect=[
                (9.93, 106.34), (11.94, 108.44),
            ]),
            patch('app.services.maps_service.requests.get', side_effect=osrm) as route,
        ):
            result, _ = self.finish(activities)

        day = result['days'][0]
        stops = day['activities']
        self.assertEqual(activities, original)
        self.assertEqual(stops[2]['location_id'], 'VL-2')
        self.assertEqual((stops[2]['lat'], stops[2]['lng']), (11.942, 108.444))
        self.assertEqual([stops[2]['travel_minutes'], stops[3]['travel_minutes']], [6, 8])
        level = select_budget_level(self.trip.budget, self.trip.people, self.trip.days)
        self.assertEqual(stops[2]['estimated_cost'], estimate_food_cost(
            'lunch', self.trip.people, level, destination=self.trip.destination,
        ))
        self.assertEqual(day['route_summary'], {'distance_km': 12.0, 'duration_minutes': 25})
        self.assertTrue(any(
            call.args[0].endswith('108.443,11.941;108.442,11.94;108.444,11.942;108.445,11.943')
            for call in route.call_args_list
        ))
        self.assertEqual(
            result['budget_summary']['breakdown']['transport'],
            estimate_transport_cost_details(212, self.trip.people, 'driving', 1)['estimated_cost'],
        )

    def test_cafe_snack_uses_another_cafe_instead_of_a_restaurant(self):
        self.identified(located('Cà phê A', 'VL-1'))
        self.catalog.return_value = [
            located('Nhà hàng B', 'VL-2'),
            located('Cà phê C', 'VL-3', lat=11.941),
        ]
        result, _ = self.finish([
            activity('07:30', 'Cà phê A', 'Uống cà phê', location_id='VL-1'),
            activity('14:00', 'Cà phê A', 'Cà phê và ăn nhẹ', location_id='VL-1'),
        ])
        self.assertEqual(result['days'][0]['activities'][1]['location_id'], 'VL-3')

    def test_alternative_with_no_time_to_reach_it_is_skipped(self):
        self.trip.transport = 'driving'
        self.identified(located('Quán A', 'VL-1'))
        self.catalog.return_value = [located('Quán B', 'VL-2', lat=11.941)]
        with patch('app.services.ai_service.route_summary', return_value={
            'distance_km': 6, 'duration_minutes': 120,
        }):
            result, _ = self.finish([
                activity('07:30', 'Quán A', 'Ăn sáng', location_id='VL-1'),
                activity('08:30', 'Quán A', 'Ăn sáng lần hai', location_id='VL-1'),
            ])
        self.assertEqual(result['days'][0]['activities'][1]['location'], 'Chưa xác định địa điểm')

    def test_generate_sends_trip_wide_rule_and_deduplicates_gemini_response(self):
        self.identified(located('Quán bánh mì A', 'VL-1'))
        payload = {'days': [{'activities': [
            activity('07:30', 'Quán bánh mì A', 'Ăn sáng', location_id='VL-1'),
            activity('13:30', 'Quán bánh mì A', 'Ăn trưa', location_id='VL-1'),
        ]}]}
        gemini = {'candidates': [{'content': {'parts': [{'text': json.dumps(payload)}]}}]}
        with (
            patch.dict('os.environ', {'GEMINI_API_KEY': 'test', 'GEMINI_MODEL': 'test'}),
            patch('app.services.ai_service.reference_places', return_value=[]),
            patch('app.services.ai_service._generate_gemini_content', return_value=gemini) as generate_mock,
        ):
            result = generate(self.trip)
        prompt = generate_mock.call_args.args[2]
        self.assertIn('chỉ xuất hiện một lần trong toàn bộ chuyến đi', prompt)
        self.assertIn('Có thể dùng lại nơi lưu trú', prompt)
        self.assertEqual(result['itinerary']['days'][0]['activities'][1]['location'], 'Chưa xác định địa điểm')


class BranchGeocodingTests(OfflineTestCase):
    def test_detailed_address_selects_the_correct_mysql_branch(self):
        rows = [
            located('Quán ăn A', 'VL-1', lat=11.94, address='12 Đường A, Đà Lạt'),
            located('Quán ăn A', 'VL-2', lat=11.95, address='16 Đường A, Đà Lạt'),
        ]
        with patch('app.services.geocoding_service.search_verified_locations', return_value=rows):
            first = geocode_location_with_source('Quán ăn A', 'Đà Lạt', address='12 Đường A', category='food')
            second = geocode_location_with_source('Quán ăn A', 'Đà Lạt', address='16 Đường A', category='food')
        self.assertEqual(first['location_id'], 'VL-1')
        self.assertEqual(second['location_id'], 'VL-2')
        self.assertEqual(second['coordinates'], (11.95, 108.442))

    def test_addressed_branch_falls_back_to_matching_nominatim_result(self):
        rows = [located('Quán ăn A', 'VL-1', address='12 Đường A, Đà Lạt')]
        results = [
            {
                'name': 'Quán ăn A', 'display_name': 'Quán ăn A, Đà Lạt',
                'address': {'house_number': number, 'road': 'Đường A', 'city': 'Đà Lạt'},
                'lat': lat, 'lon': '108.442', 'category': 'amenity', 'type': 'restaurant',
                'osm_type': 'node', 'osm_id': int(number),
            }
            for number, lat in [('12', '11.94'), ('16', '11.95')]
        ]
        with (
            patch('app.services.geocoding_service.search_verified_locations', return_value=rows),
            patch('app.services.geocoding_service.geocode_city', return_value=(11.94, 108.442)),
            patch('app.services.geocoding_service.search_location', return_value=results),
        ):
            resolved = geocode_location_with_source(
                'Quán ăn A', 'Đà Lạt', address='Số nhà 16, Đường A, Đà Lạt', category='food',
            )
        self.assertIsNone(resolved['location_id'])
        self.assertEqual(resolved['map_id'], 'node/16')
        self.assertEqual(resolved['coordinates'], (11.95, 108.442))

    def test_small_catalogue_lookup_does_not_limit_later_replacement_search(self):
        from app.services.location_service import get_location_catalog

        candidates = [located(f'Quán {index}', f'VL-{index}') for index in range(3)]
        with patch(
            'app.services.location_service._get_location_catalog', return_value=tuple(candidates),
        ) as load_catalogue:
            first = get_location_catalog('Đà Lạt', category='food', limit=1)
            wider = get_location_catalog('Đà Lạt', category='food', limit=3)
        self.assertEqual(first, candidates[:1])
        self.assertEqual(wider, candidates)
        load_catalogue.assert_called_once()
