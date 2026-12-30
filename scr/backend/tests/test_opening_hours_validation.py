from datetime import date
from functools import partial
from types import SimpleNamespace
from unittest.mock import Mock, patch

from app.main import TripInput
from app.services import ai_service, geocoding_service
from app.services.itinerary_timing import audit_timing, schedule_day
from app.services.opening_hours import hours_fit, local_trip_date
from app.services.trip_routes import build_trip_routes
from tests.support import OfflineTestCase


MONDAY = date(2026, 12, 21)
TUESDAY = date(2026, 12, 22)


def visit(index, time, *, hours=None, longitude=108.21, duration=60, **fields):
    return {
        '_source_index': index, 'location': f'Điểm {index}', 'category': 'sightseeing',
        'time': time, 'duration_minutes': duration, 'lat': 16.06, 'lng': longitude,
        '_opening_hours': hours, **fields,
    }


class OpeningHoursValidationTests(OfflineTestCase):
    def test_published_city_garden_hours_include_a_visit_ending_at_closing(self):
        place = {'category': 'sightseeing', 'location': 'Vườn Hoa Thành Phố Đà Lạt'}
        draft = {'time': '16:30', 'activity': 'Tham quan vườn hoa', 'duration_minutes': 90}
        item = {**place, **draft}
        trip = SimpleNamespace(destination='Đà Lạt', days=3, preferences=[])
        ai_service._timed_activity(item, draft, place, trip)
        self.assertEqual(item['opening_hours_source_url'], 'https://dalat.vn/vi/vuonhoathanhpho')
        self.assertIs(hours_fit(item['_opening_hours'], 990, 90), True)
        self.assertIs(hours_fit(item['_opening_hours'], 990, 91), False)

    def test_recurring_schedule_with_closed_day_and_no_departure_date(self):
        hours = 'Mo-Su 08:00-18:00; Mo off; Sa-Su 09:00-16:00'
        self.assertIs(hours_fit(hours, 540, 60, local_date=MONDAY), False)
        self.assertIs(hours_fit(hours, 540, 60, local_date=TUESDAY), True)
        self.assertIsNone(hours_fit(hours, 540, 60))
        self.assertIs(hours_fit(hours, 1100, 30), False)
        self.assertIs(hours_fit('Mo-Su 08:00-18:00', 540, 60), True)

    def test_split_hours_validate_the_whole_activity_and_allow_exact_close(self):
        hours = 'Tu-Fr 08:00-11:00,13:00-17:00'
        self.assertIs(hours_fit(hours, 630, 30, local_date=TUESDAY), True)
        self.assertIs(hours_fit(hours, 630, 31, local_date=TUESDAY), False)
        self.assertIs(hours_fit(hours, 680, 60, local_date=TUESDAY), False)
        self.assertIs(hours_fit(hours, 780, 60, local_date=TUESDAY), True)

    def test_overnight_hours_use_the_previous_weekday_and_cover_midnight(self):
        for hours in ('Mo 22:00-02:00', 'Mo 22:00-26:00'):
            self.assertIs(hours_fit(hours, 1410, 120, local_date=MONDAY), True)
            self.assertIs(hours_fit(hours, 60, 60, local_date=TUESDAY), True)
            self.assertIs(hours_fit(hours, 60, 61, local_date=TUESDAY), False)
        self.assertIs(hours_fit('24/7', 1430, 90, local_date=TUESDAY), True)
        self.assertIs(hours_fit('Mo 22:00-24:00; Tu 00:00-02:00', 1410, 90, local_date=MONDAY), True)

    def test_missing_and_unsupported_hours_stay_uncertain(self):
        for hours in (None, 'sunrise-sunset', 'Mo-Su 08:00-17:00; PH off', '08:78-19:00'):
            self.assertIsNone(hours_fit(hours, 700, 60))

    def test_early_arrival_waits_until_the_exact_opening_minute(self):
        activities, _, report = schedule_day(
            [visit(1, '07:30', hours='08:02-09:02')], 1, 0, 'walking', None, hours_fit,
        )
        self.assertEqual((activities[0]['time'], activities[0]['end_time']), ('08:02', '09:02'))
        self.assertEqual(report['adjusted_activities'], 1)

    def test_visit_does_not_shrink_to_fit_and_reason_is_reported(self):
        activities, _, report = schedule_day(
            [visit(1, '08:30', hours='08:00-09:00')], 1, 0, 'walking', None, hours_fit,
        )
        self.assertEqual(activities, [])
        self.assertEqual(report['unscheduled_activities'][0]['reason'], 'opening_hours')

    def test_reorders_closed_visit_without_displacing_lunch(self):
        activities = [
            visit(1, '08:30', hours='10:00-11:00'),
            visit(2, '09:00', hours='09:00-10:00'),
            visit(3, '12:00', category='food', _meal='lunch', _protected=True, _window=(660, 900)),
        ]
        chosen, _, report = schedule_day(
            activities, 1, 0, 'walking', None, hours_fit, buffered=True, recover_closed=True,
        )
        self.assertEqual([item['_source_index'] for item in chosen], [2, 1, 3])
        self.assertEqual(chosen[-1]['time'], '12:00')
        self.assertFalse(report['unscheduled_activities'])

    def test_measured_travel_buffer_unknown_leg_and_same_place_rest(self):
        entries = [
            visit(1, '08:00', duration=30),
            visit(2, '08:30', longitude=108.23, duration=30),
            visit(3, '09:30', longitude=108.23, duration=15, category='other',
                  activity='Nghỉ ngơi', _same_place_rest=True),
            visit(4, '09:45', longitude=None),
        ]
        router = Mock(return_value={'legs': [{'distance_km': 2, 'duration_minutes': 10},
                                             {'distance_km': 0, 'duration_minutes': 0}]})
        chosen, _, timing = schedule_day(entries, 1, 0, 'driving', router, hours_fit, buffered=True)
        router.assert_called_once()
        self.assertEqual((chosen[1]['time'], chosen[1]['travel_source'], chosen[1]['travel_buffer_minutes']),
                         ('08:45', 'osrm', 5))
        self.assertEqual(chosen[2]['travel_minutes'], 0)
        self.assertGreaterEqual(chosen[3]['travel_minutes'], 20)
        days = [{'day': 1, 'activities': chosen, 'timing': timing}]
        route = build_trip_routes({'days': days, 'transport': 'driving'})
        self.assertEqual(route['total']['unknown_legs'], 1)
        self.assertEqual(audit_timing(days, route, 1)['overlaps'], 0)

    def test_overnight_departure_reserves_rest_and_next_day_transfer(self):
        outbound = visit(-10, '22:00', duration=450, intercity_direction='outbound', category='transport',
                         arrival_rest_minutes=30, _protected=True)
        first, carry, _ = schedule_day([outbound], 1, 0, 'driving', None, hours_fit, buffered=True)
        self.assertEqual((first[0]['end_day'], first[0]['end_time'], carry), (2, '05:30', 360))
        anchor = {**first[0], '_source_index': 'previous_day'}
        second, _, _ = schedule_day([visit(1, '06:00', longitude=108.23)], 2, carry,
                                    'driving', None, hours_fit, buffered=True, anchor=anchor)
        self.assertNotEqual(second[0]['travel_source'], 'none')
        self.assertGreater(second[0]['time'], '06:00')

    def test_duration_by_type_and_reference_without_using_draft_opening_hours(self):
        trip = SimpleNamespace(destination='Ninh Bình', days=2, preferences=['Thiên nhiên'])
        raw = {'activity': 'Đi thuyền', 'opening_hours': '24/7', 'duration_minutes': 15}
        item = {**raw, 'category': 'sightseeing', 'location': 'Tràng An'}
        ai_service._timed_activity(item, raw, {'category': 'sightseeing', 'location': 'Tràng An'}, trip)
        self.assertEqual((item['duration_minutes'], item['duration_source']), (120, 'reference'))
        self.assertNotIn('_opening_hours', item)
        for place, bounds in [('Chùa Mẫu', (30, 60)), ('Di tích Mẫu', (45, 90)),
                              ('Bảo tàng Mẫu', (60, 120)), ('Bãi biển Mẫu', (60, 120)),
                              ('Khu du lịch sinh thái Mẫu', (90, 180)), ('Khu vui chơi Mẫu', (120, 240))]:
            self.assertEqual(ai_service._timing_duration_bounds(
                {'category': 'sightseeing', 'location': place, 'activity': 'Tham quan'}, None,
            )[1:], bounds)

    def test_closed_museum_is_moved_to_an_open_day(self):
        trip = SimpleNamespace(departure_date=MONDAY, destination='Cần Thơ', days=2,
                               transport='walking', preferences=[], budget=5_000_000, people=2)
        place = ai_service._catalogue_stop(
            {'name': 'Bảo tàng Cần Thơ', 'category': 'sightseeing', 'lat': 10.03, 'lng': 105.78}, trip,
        )
        days = [[(0, {'time': '08:30', 'activity': 'Tham quan', 'category': 'sightseeing'}, place)], []]
        ai_service._recover_trip_visits(days, [], trip, 'economy')
        self.assertFalse(days[0])
        self.assertEqual(days[1][0][1]['_timing_change'], 'moved_day')
        self.assertEqual(local_trip_date(trip, 2), TUESDAY)

    def test_single_day_can_replace_closed_venue_with_same_type(self):
        trip = SimpleNamespace(departure_date=MONDAY, destination='Cần Thơ', days=1,
                               transport='walking', preferences=[], budget=5_000_000, people=2)
        place = ai_service._catalogue_stop(
            {'name': 'Bảo tàng Cần Thơ', 'category': 'sightseeing', 'lat': 10.03, 'lng': 105.78}, trip,
        )
        candidate = {'name': 'Bảo tàng Mẫu', 'category': 'sightseeing',
                     'lat': 10.032, 'lng': 105.782, 'source': 'OpenStreetMap - Overpass',
                     'dining_tags': {'opening_hours': 'Mo 08:00-17:00'}}
        days = [[(0, {'time': '08:30', 'activity': 'Tham quan', 'category': 'sightseeing'}, place)]]
        ai_service._recover_trip_visits(days, [candidate], trip, 'economy')
        self.assertEqual(days[0][0][2]['location'], candidate['name'])
        self.assertEqual(days[0][0][1]['_original_venue'], place['location'])

    def test_user_times_override_the_draft_and_the_daytime_return_heuristic(self):
        trip = TripInput(departure='Hà Nội', destination='Ninh Bình', days=2, budget=5_000_000,
                         people=2, departure_date=MONDAY, departure_time='21:00', return_time='18:00')
        stops = [[], []]
        leg = {'duration_minutes': 360, 'distance_km': 280, 'source': 'osrm'}
        with (
            patch.object(ai_service, 'geocode_location', side_effect=[(21.03, 105.85), (20.25, 105.97)]),
            patch.object(ai_service, 'intercity_routes', return_value=[leg, leg]),
        ):
            ai_service._intercity_plan(stops, trip, [], prefer_daytime_return=True)
        self.assertEqual(stops[0][0][1]['time'], '21:00')
        self.assertEqual(stops[1][0][1]['time'], '18:00')

    def test_reference_without_coordinates_does_not_block_dynamic_lookup(self):
        place = {
            'name': 'Bảo tàng Cần Thơ', 'lat': '10.033', 'lon': '105.786',
            'category': 'tourism', 'type': 'museum', 'osm_type': 'node', 'osm_id': 123,
            'display_name': 'Bảo tàng Cần Thơ, Cần Thơ, Việt Nam',
            'address': {'city': 'Cần Thơ', 'country': 'Việt Nam'},
        }
        with (
            patch.object(geocoding_service, 'search_verified_locations', return_value=[]),
            patch.object(geocoding_service, 'geocode_city', return_value=(10.03, 105.78)),
            patch.object(geocoding_service, 'search_location', return_value=[place]) as search,
        ):
            result = geocoding_service.geocode_location_with_source(
                'Bảo tàng Cần Thơ', 'Cần Thơ', 'Cần Thơ', category='sightseeing', role='sightseeing',
            )
        search.assert_called_once()
        self.assertEqual(result['coordinates'], (10.033, 105.786))
        self.assertEqual(result['source_url'], 'https://www.openstreetmap.org/node/123')

    def test_one_day_fallback_does_not_add_overnight_stay(self):
        trip = TripInput(departure='Cần Thơ', destination='Cần Thơ', days=1,
                         budget=1_000_000, people=1, transport='walking')
        with (
            patch.object(ai_service, 'geocode_city', return_value=(None, None)),
            patch.object(ai_service, 'get_location_catalog', return_value=[]),
            patch.object(ai_service, 'find_verified_location', return_value=(None, None)),
            patch.object(ai_service, 'find_nearby_restaurants', return_value=[]),
            patch.object(ai_service, 'suggest_verified_alternative', return_value=None),
        ):
            itinerary = ai_service.finalize({'days': [{'activities': []}]}, trip, [],
                                            optimize_timing=True, catalogue=[])
        self.assertFalse(any(item['category'] == 'accommodation' for item in itinerary['days'][0]['activities']))
        self.assertEqual(itinerary['budget_summary']['breakdown']['accommodation'], 0)
        self.assertFalse(itinerary['timing_validation']['missing_checkin'])
        self.assertFalse(itinerary['timing_validation']['missing_checkout'])
