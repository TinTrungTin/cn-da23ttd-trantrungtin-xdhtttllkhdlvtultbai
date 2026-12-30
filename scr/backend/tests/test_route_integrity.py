from unittest.mock import Mock, patch

from app.services import maps_service as maps
from app.services.geocoding_service import valid_coordinate_pair, _search_locations
from app.services.optimizer import is_flexible
from app.services.trip_routes import build_trip_routes
from tests.support import OfflineTestCase


class RouteIntegrityTests(OfflineTestCase):
    def test_region_conflict_does_not_accept_a_local_namesake(self):
        with patch('app.services.geocoding_service.search_verified_locations') as lookup:
            self.assertEqual(_search_locations('Quán Mẫu', 'Hà Nội', 'food', limit=1,
                                               administrative_region='Đà Nẵng'), [])
            lookup.assert_not_called()

    def test_two_branches_need_a_distinguishing_address(self):
        rows = [dict(name='Quán Mẫu', address=f'{n} Lê Lợi', lat=10+n/100, lng=106) for n in (1, 2)]
        with patch('app.services.geocoding_service.search_verified_locations', return_value=rows):
            self.assertEqual(_search_locations('Quán Mẫu', 'Đà Nẵng', 'food', limit=1), [])
            self.assertEqual(_search_locations('Quán Mẫu', 'Đà Nẵng', 'food', limit=1,
                                               address='2 Lê Lợi'), [rows[1]])

    def setUp(self):
        super().setUp()
        self.points = [dict(lat=10 + n / 100, lng=106, location=f'P{n}') for n in range(3)]

    def reply(self, pairs):
        legs = [dict(distance=1500, duration=120, steps=[{'geometry': {'coordinates': pair}}])
                for pair in pairs]
        response = Mock(status_code=200)
        response.json.return_value = dict(code='Ok', routes=[dict(
            distance=1500 * len(legs), duration=120 * len(legs), legs=legs)])
        return response

    def test_reuse_only_measured_direction(self):
        reply = self.reply([[[106, 10], [106, 10.01]], [[106, 10.01], [106, 10.02]]])
        with patch.object(maps.requests, 'get', return_value=reply) as request:
            maps.route_summary(self.points)
            segment = maps.route_summary(self.points[1:], include_legs=True)
            self.assertEqual(segment['legs'][0]['distance_km'], 1.5)
            request.assert_called_once()
            self.assertIsNone(maps.route_summary(self.points, 'walking'))
            request.return_value = self.reply([[[106, 10.02], [106, 10.01]]])
            self.assertIsNotNone(maps.route_summary(self.points[:0:-1]))
            self.assertEqual(request.call_count, 2)

    def test_reversed_or_corrupt_osrm_is_not_cached(self):
        for coords in ([[106, 10.01], [106, 10]], [[106, 10], [106, 80]], [None, None]):
            with patch.object(maps.requests, 'get', return_value=self.reply([coords])):
                self.assertIsNone(maps.route_summary(self.points[:2]))
        self.assertFalse(maps.route_cache)

    def test_hotel_change_overnight_and_unnamed_rest(self):
        a, b, c = self.points
        route = build_trip_routes({'transport': 'walking', 'days': [
            {'day': 1, 'activities': [a, {'is_rest': True}, dict(b, is_overnight=True)]},
            {'day': 2, 'activities': [dict(b, category='accommodation'), c, dict(a, is_overnight=True)]},
        ]})
        self.assertEqual([(l['day'], l['from'], l['to']) for l in route['legs']],
                         [(1, 1, 2), (2, 3, 4), (2, 4, 5)])
        self.assertEqual(route['total']['estimated_legs'], 3)

    def test_appointment_and_coordinate_types(self):
        self.assertFalse(is_flexible(dict(self.points[0], category='sightseeing', _appointment=True)))
        self.assertFalse(valid_coordinate_pair(True, 106))
        self.assertFalse(valid_coordinate_pair(10, float('nan')))

    def test_invalid_saved_measurements_leave_totals_unknown(self):
        first, second = self.points[:2]
        leg = dict(distance_km=-1, duration_minutes=2, source='osrm')
        route = build_trip_routes({'transport': 'driving', 'days': [
            {'day': 1, 'activities': [first, dict(second, _route_in=leg)]}]})
        self.assertIsNone(route['total']['distance_km'])
        self.assertEqual(route['local']['unknown_legs'], 1)
