import json
from unittest.mock import Mock, patch

from app.main import SaveInput, TripInput, create_itinerary, get_trip, save_trip
from app.services import ai_service, maps_service
from app.services.api_budget import itinerary_api_budget
from app.services.itinerary_timing import schedule_day
from app.services.trip_routes import build_trip_routes
from tests.support import OfflineTestCase
from tests.test_itinerary_duplicates import activity, located


CASES = [
    ('Trà Vinh', 'Đà Lạt', 3, 'driving', (9.9347, 106.3452), (11.9404, 108.4583)),
    ('TP.HCM', 'Vũng Tàu', 2, 'driving', (10.7769, 106.7009), (10.346, 107.0843)),
    ('Hà Nội', 'Ninh Bình', 2, 'driving', (21.0285, 105.8542), (20.2506, 105.9745)),
    ('Cần Thơ', 'Cần Thơ', 1, 'walking', (10.033, 105.787), (10.033, 105.787)),
    ('Đà Nẵng', 'Hội An', 6, 'driving', (16.0471, 108.2068), (15.8801, 108.338)),
]


def fixture_trip(case, *, people=2, budget=10_000_000, preferences=()):
    departure, destination, count, transport, origin, target = case
    trip = TripInput(departure=departure, destination=destination, days=count,
                     transport=transport, people=people, budget=budget, preferences=list(preferences))
    verified, days = {}, []

    def visit(index, time, name, description, category, offset, **tags):
        key = f'VL-{index}'
        verified[key] = {**located(name, key, lat=target[0] + offset, lng=target[1] + offset,
                                  category=category, destination=destination), **tags}
        return activity(time, name, description, category, location_id=key)

    for index in range(count):
        day = [visit(3 * index + 1, '09:30', f'Bảo tàng kiểm thử {index + 1}', 'Tham quan',
                     'sightseeing', .006 + .001 * index, opening_hours='09:00-11:00'),
               visit(3 * index + 2, '12:00', f'Quán trưa kiểm thử {index + 1}', 'Ăn trưa',
                     'food', .010 + .001 * index, amenity='restaurant'),
               visit(3 * index + 3, '14:00', f'Công viên kiểm thử {index + 1}', 'Dạo chơi',
                     'sightseeing', .018 + .001 * index)]
        if index == 0 and count > 1:
            day.append(visit(100, '17:00', 'Khách sạn kiểm thử', 'Lưu trú qua đêm', 'accommodation', .015))
        if count == 3 and index == 1:
            verified.pop('VL-4')
        days.append({'activities': day})

    def geocode(name, *_):
        return origin if name == departure else target

    def mock_osrm(url, **kwargs):
        coordinates = [tuple(map(float, item.split(','))) for item in url.rsplit('/', 1)[1].split(';')]
        legs = []
        for first, second in zip(coordinates, coordinates[1:]):
            km = maps_service.straight_line_distance_km(first[::-1], second[::-1]) * 1.25
            legs.append({'distance': km * 1000, 'duration': km / 52 * 3600,
                         'steps': [{'geometry': {'coordinates': [first, second]}}]})
        response = Mock(status_code=200)
        response.json.return_value = {'code': 'Ok', 'routes': [{
            'distance': sum(leg['distance'] for leg in legs), 'duration': sum(leg['duration'] for leg in legs),
            'legs': legs,
        }]}
        return response

    def generate(data):
        warnings = []
        return {'mode': 'ai', 'warnings': warnings,
                'itinerary': ai_service.finalize({'days': days}, data, warnings, optimize_timing=True)}

    with (
        patch('app.main.generate', side_effect=generate),
        patch.object(ai_service, 'geocode_location', side_effect=geocode),
        patch.object(ai_service, 'geocode_location_with_source', return_value={'coordinates': (None, None), 'source': None}),
        patch.object(ai_service, 'find_verified_location_by_id', side_effect=lambda key, *_: verified.get(key)),
        patch.object(ai_service, 'get_location_catalog', return_value=[]),
        patch.object(ai_service, 'find_nearby_restaurants', return_value=[]),
        patch.object(ai_service, 'suggest_verified_alternative', return_value=None),
        patch.object(ai_service, 'remember_verified_places', return_value=0),
        patch.object(maps_service.requests, 'get', side_effect=mock_osrm),
        itinerary_api_budget() as budget,
    ):
        return create_itinerary(trip), dict(budget.calls)


class TripRouteTests(OfflineTestCase):
    def test_five_trip_scenarios_and_api_budget(self):
        for case in CASES:
            with self.subTest(trip=case[:4]):
                result, calls = fixture_trip(case)
                itinerary = result['itinerary']
                route = itinerary['trip_route']
                self.assertEqual(len(route['days']), case[2])
                self.assertLessEqual(calls.get('osrm', 0), 5)
                if case[3] == 'walking':
                    self.assertEqual(calls.get('osrm', 0), 0)
                    self.assertTrue(all(leg['source'] == 'estimate' for leg in route['legs']))
                else:
                    self.assertTrue(any(a.get('is_checkout') for a in itinerary['days'][-1]['activities']))
                    timing = itinerary['intercity_timing']
                    self.assertTrue(timing['return']['arrival_time'])
                    self.assertGreater(route['outbound']['distance_km'], 0)
                    self.assertGreater(route['return']['distance_km'], 0)
                    self.assertTrue(any(leg.get('geometry') for leg in route['legs'] if leg['kind'] == 'return'))
                    self.assertIn('departure', [stop['kind'] for stop in route['stops']])
                    self.assertIn('return', [stop['kind'] for stop in route['stops']])
                if case[2] == 3:
                    self.assertFalse(route['total']['complete'])
                    self.assertIsNone(route['total']['duration_minutes'])
                    self.assertGreater(route['local']['unknown_legs'], 0)
                else:
                    self.assertAlmostEqual(route['total']['distance_km'], sum(
                        route[kind]['distance_km'] for kind in ('local', 'outbound', 'return')), places=1)
                self.assertFalse(any(stop['activity'] == 'Nghỉ ngơi' for stop in route['stops']))

    def test_legacy_payload_is_read_without_using_an_old_partial_osrm_total(self):
        legacy = {'departure': 'Hà Nội', 'destination': 'Ninh Bình', 'days': [{'day': 1,
            'activities': [{'role': 'departure', 'location': 'Hà Nội', 'lat': 21.03, 'lng': 105.85},
                           {'location': 'Nhà hàng', 'category': 'food', 'lat': 20.25, 'lng': 105.97},
                           {'location': 'Nhà hàng', 'activity': 'Nghỉ ngơi', 'category': 'other', 'lat': 20.25, 'lng': 105.97},
                           {'location': 'Điểm chưa rõ'},
                           {'role': 'return', 'location': 'Hà Nội', 'lat': 21.03, 'lng': 105.85}],
            'route_summary': {'distance_km': 49.36, 'duration_minutes': 64}}]}
        database = Mock()
        database.scalar.return_value = Mock(payload=json.dumps({'mode': 'ai', 'itinerary': legacy}))
        with patch('app.main.SessionLocal') as session:
            session.return_value.__enter__.return_value = database
            result = get_trip(1, 99)['itinerary']['trip_route']
        self.assertEqual(len(result['stops']), 4)
        self.assertFalse(result['total']['complete'])
        self.assertIsNone(result['total']['known_distance_km'])
        self.assertEqual(maps_service.get_osrm_request_stats()['osrm'], 0)

    def test_gap_does_not_link_points_and_no_mode_is_guessed(self):
        stops = [{'location': 'A', 'lat': 10, 'lng': 106}, {'location': 'B'},
                 {'location': 'C', 'lat': 10.1, 'lng': 106}]
        route = build_trip_routes({'days': [{'day': 1, 'activities': stops}]})
        self.assertEqual([(leg['from'], leg['to'], leg['source']) for leg in route['legs']],
                         [(1, 2, 'unknown'), (2, 3, 'unknown')])

    def test_day_with_only_free_rest_keeps_real_stops_connected(self):
        route = build_trip_routes({'transport': 'walking', 'days': [
            {'day': 1, 'activities': [{'location': 'A', 'lat': 10, 'lng': 106}]},
            {'day': 2, 'activities': [{'location': 'Nghỉ ngơi tự do', 'free_rest': True}]},
            {'day': 3, 'activities': [{'location': 'B', 'lat': 10.01, 'lng': 106}]},
        ]})
        self.assertEqual([s['location'] for s in route['stops']], ['A', 'B'])
        self.assertEqual([(leg['from'], leg['to'], leg['source']) for leg in route['legs']],
                         [(1, 2, 'estimate')])

    def test_unmapped_rest_at_a_different_place_remains_a_separate_gap(self):
        stops = [{'location': 'Quán ăn'}, {'location': 'Điểm nghỉ', 'activity': 'Nghỉ ngơi'},
                 {'location': 'Bảo tàng', 'lat': 10.1, 'lng': 106}]
        route = build_trip_routes({'days': [{'day': 1, 'activities': stops}]})
        self.assertEqual([point['location'] for point in route['stops']], ['Quán ăn', 'Điểm nghỉ', 'Bảo tàng'])
        self.assertEqual(route['total']['unknown_legs'], 2)

    def test_osrm_geometry_and_stats_are_reused_from_the_same_cache_entry(self):
        points = [{'lat': 10, 'lng': 106}, {'lat': 10.1, 'lng': 106.2}]
        response = Mock(status_code=200)
        response.json.return_value = {'code': 'Ok', 'routes': [{'distance': 2000, 'duration': 120,
            'legs': [{'distance': 2000, 'duration': 120, 'steps': [
                {'geometry': {'coordinates': [[106, 10], [106.1, 10.05]]}},
                {'geometry': {'coordinates': [[106.1, 10.05], [106.2, 10.1]]}},
            ]}]}]}
        with patch.object(maps_service.requests, 'get', return_value=response) as request:
            maps_service.route_summary(points)
            route = maps_service.route_summary(points, include_legs=True)
        self.assertEqual(request.call_count, 1)
        self.assertEqual(route['legs'][0]['geometry'], ((10, 106), (10.05, 106.1), (10.1, 106.2)))

    def test_sightseeing_hours_use_verified_data_and_unknown_hours_are_flagged(self):
        result, _ = fixture_trip(CASES[3])
        visits = [a for a in result['itinerary']['days'][0]['activities'] if a['category'] == 'sightseeing']
        self.assertEqual([visit['opening_hours_status'] for visit in visits], ['fits', 'unverified'])
        self.assertLessEqual(visits[0]['end_time'], '11:00')

    def test_checkout_is_rescheduled_earlier_when_a_protected_stop_blocks_it(self):
        anchor = {'lat': 20.25, 'lng': 105.97, '_protected': True}
        hotel = {**anchor, '_source_index': 1, 'location': 'Khách sạn', 'time': '10:30',
                 '_checkout': True, '_window': (360, 720), 'duration_minutes': 45}
        fixed = {**anchor, '_source_index': 2, 'location': 'Lịch hẹn', 'time': '08:00',
                 '_appointment': True, 'duration_minutes': 240}
        scheduled, _, _ = schedule_day([fixed, hotel], 2, 0, 'walking', Mock(), ai_service._hours_fit)
        self.assertEqual([item['location'] for item in scheduled], ['Khách sạn', 'Lịch hẹn'])
        self.assertEqual(scheduled[1]['time'], '08:00')

    def test_large_route_round_trips_without_overflowing_mysql_text(self):
        geometry = [[10 + i / 100_000, 106 + i / 100_000] for i in range(10_000)]
        data = SaveInput(itinerary={'destination': 'Đà Lạt', 'trip_route': {'legs': [{'geometry': geometry}]}})
        self.assertGreater(len(data.model_dump_json().encode()), 65_535)
        with patch('app.main.SessionLocal') as session:
            database = session.return_value.__enter__.return_value
            save_trip(data, 99)
            record = database.add.call_args.args[0]
            self.assertTrue(record.payload.startswith('zlib:'))
            self.assertLessEqual(len(record.payload.encode()), 65_535)
            database.scalar.return_value = record
            self.assertEqual(get_trip(1, 99)['itinerary']['trip_route']['legs'][0]['geometry'], geometry)
